#!/usr/bin/env node

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

export const DEFAULT_EXCLUDE_PATTERNS = [
  ".DS_Store",
  ".git",
  "node_modules",
  "__pycache__",
  "*.pyc",
  ".venv",
  "venv",
  ".env",
  ".env.*",
  "*.pem",
  "*.key",
  "*.p12",
  "*.pfx",
  "credentials*",
  "secrets*",
];

export function expandHome(inputPath) {
  if (!inputPath) return inputPath;
  if (inputPath === "~") return os.homedir();
  if (inputPath.startsWith("~/")) {
    return path.join(os.homedir(), inputPath.slice(2));
  }
  return inputPath;
}

export function resolveConfigPath(baseDir, rawPath) {
  const expanded = expandHome(rawPath);
  return path.isAbsolute(expanded) ? expanded : path.resolve(baseDir, expanded);
}

export function loadConfig(configPath = path.join(__dirname, "config.json")) {
  const absConfigPath = path.resolve(configPath);
  const configDir = path.dirname(absConfigPath);
  const raw = JSON.parse(fs.readFileSync(absConfigPath, "utf8"));

  return {
    configPath: absConfigPath,
    configDir,
    sourceDir: resolveConfigPath(
      configDir,
      raw.sourceDir || "~/.gemini/config/skills"
    ),
    lockFile: resolveConfigPath(
      configDir,
      raw.lockFile || "~/.agents/.skill-lock.json"
    ),
    manifestFile: resolveConfigPath(
      configDir,
      raw.manifestFile || "./skills-manifest.json"
    ),
    localSkillsDir: resolveConfigPath(
      configDir,
      raw.localSkillsDir || "./local-skills"
    ),
    stateFile: resolveConfigPath(
      configDir,
      raw.stateFile || "~/.config/skill-sync/state.json"
    ),
    manualOnly: {
      enabled: raw.manualOnly?.enabled === true,
      exempt: Array.isArray(raw.manualOnly?.exempt) ? raw.manualOnly.exempt : [],
    },
    excludePatterns: Array.isArray(raw.excludePatterns)
      ? raw.excludePatterns
      : DEFAULT_EXCLUDE_PATTERNS,
    harnesses: (raw.harnesses || []).map((h) => ({
      ...h,
      targetDir: resolveConfigPath(configDir, h.targetDir),
      mode: h.mode || "copy",
      enabled: h.enabled !== false,
    })),
  };
}

export function loadState(stateFile) {
  if (!fs.existsSync(stateFile)) {
    return { targets: {} };
  }
  try {
    const parsed = JSON.parse(fs.readFileSync(stateFile, "utf8"));
    return { targets: parsed.targets || {} };
  } catch {
    return { targets: {} };
  }
}

export function saveState(stateFile, state) {
  fs.mkdirSync(path.dirname(stateFile), { recursive: true });
  fs.writeFileSync(stateFile, JSON.stringify(state, null, 2) + "\n", "utf8");
}

function wildcardToRegex(pattern) {
  const escaped = pattern.replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*");
  return new RegExp(`^${escaped}$`, "i");
}

export function createExcludeMatcher(patterns = DEFAULT_EXCLUDE_PATTERNS) {
  const regexes = patterns.map(wildcardToRegex);
  return (entryName) => regexes.some((re) => re.test(entryName));
}

/**
 * Compute a deterministic content hash for a directory tree (dereferencing symlinks).
 */
export function hashDirectory(dirPath, isExcluded = (name) => name === ".DS_Store") {
  const hash = crypto.createHash("sha256");

  function walk(currentDir, relPrefix) {
    const entries = fs
      .readdirSync(currentDir, { withFileTypes: true })
      .sort((a, b) => a.name.localeCompare(b.name));

    for (const entry of entries) {
      if (isExcluded(entry.name)) continue;
      const fullPath = path.join(currentDir, entry.name);
      const relPath = relPrefix ? `${relPrefix}/${entry.name}` : entry.name;

      let stat;
      try {
        stat = fs.statSync(fullPath);
      } catch {
        hash.update(`B:${relPath}\0`);
        continue;
      }

      if (stat.isDirectory()) {
        hash.update(`D:${relPath}\0`);
        walk(fullPath, relPath);
      } else if (stat.isFile()) {
        hash.update(`F:${relPath}\0`);
        hash.update(fs.readFileSync(fullPath));
        hash.update("\0");
      }
    }
  }

  walk(dirPath, "");
  return hash.digest("hex");
}

/**
 * Discover valid skills (subdirectories containing SKILL.md) in sourceDir.
 */
export function discoverSkills(sourceDir) {
  if (!fs.existsSync(sourceDir)) {
    return [];
  }
  const entries = fs
    .readdirSync(sourceDir, { withFileTypes: true })
    .sort((a, b) => a.name.localeCompare(b.name));

  const skills = [];
  for (const entry of entries) {
    if (entry.name.startsWith(".")) continue;
    const fullPath = path.join(sourceDir, entry.name);
    let stat;
    try {
      stat = fs.statSync(fullPath);
    } catch {
      continue;
    }
    if (!stat.isDirectory()) continue;
    const skillMd = path.join(fullPath, "SKILL.md");
    if (fs.existsSync(skillMd)) {
      skills.push({
        name: entry.name,
        sourcePath: fs.realpathSync(fullPath),
      });
    }
  }
  return skills;
}

/**
 * Check whether targetPath is a symlink whose resolved target lies inside sourceDir.
 */
export function isSymlinkIntoSource(targetPath, sourceDir) {
  let lstat;
  try {
    lstat = fs.lstatSync(targetPath);
  } catch {
    return false;
  }
  if (!lstat.isSymbolicLink()) return false;

  const rawLink = fs.readlinkSync(targetPath);
  const resolvedLink = path.resolve(path.dirname(targetPath), rawLink);
  let realSource;
  try {
    realSource = fs.realpathSync(sourceDir);
  } catch {
    realSource = path.resolve(sourceDir);
  }

  let realLink = resolvedLink;
  try {
    realLink = fs.realpathSync(resolvedLink);
  } catch {
    // Broken symlink — still check normalized path against sourceDir
  }

  return (
    realLink === realSource ||
    realLink.startsWith(realSource + path.sep) ||
    resolvedLink.startsWith(path.resolve(sourceDir) + path.sep)
  );
}

/**
 * Recursively copy a directory, dereferencing symlinks and skipping excluded names.
 * Returns list of excluded relative paths encountered.
 */
export function copyDirFiltered(
  src,
  dest,
  isExcluded = (name) => name === ".DS_Store"
) {
  const excluded = [];
  fs.cpSync(src, dest, {
    recursive: true,
    dereference: true,
    force: true,
    filter: (srcPath) => {
      if (srcPath === src) return true;
      const name = path.basename(srcPath);
      if (isExcluded(name)) {
        excluded.push(path.relative(src, srcPath));
        return false;
      }
      return true;
    },
  });
  return excluded;
}

export function enforceManualOnlyInSource(skills, manualOnlyConfig, options = {}) {
  const { dryRun = false } = options;
  const patched = [];
  if (!manualOnlyConfig?.enabled) return patched;

  const exemptSet = new Set(manualOnlyConfig.exempt || []);
  for (const skill of skills) {
    if (exemptSet.has(skill.name)) continue;

    const skillMd = path.join(skill.sourcePath, "SKILL.md");
    let patchedMd = false;
    if (fs.existsSync(skillMd)) {
      let txt = fs.readFileSync(skillMd, "utf8");
      if (txt.startsWith("---")) {
        const idx = txt.indexOf("\n---", 3);
        if (idx !== -1) {
          let fm = txt.slice(0, idx);
          const rest = txt.slice(idx);
          let changed = false;
          if (!fm.includes("disable-model-invocation:")) {
            fm = `${fm}\ndisable-model-invocation: true`;
            changed = true;
          }
          if (/^triggers:\s*\[[^\]]*\bmodel\b[^\]]*\]/m.test(fm)) {
            fm = fm.replace(/^triggers:\s*\[[^\]]*\]/m, "triggers: [user]");
            changed = true;
          }
          if (changed) {
            if (!dryRun) {
              fs.writeFileSync(skillMd, `${fm}${rest}`, "utf8");
            }
            patchedMd = true;
          }
        }
      }
    }

    const yamlPath = path.join(skill.sourcePath, "agents", "openai.yaml");
    let patchedYaml = false;
    if (!fs.existsSync(yamlPath)) {
      if (!dryRun) {
        fs.mkdirSync(path.dirname(yamlPath), { recursive: true });
        fs.writeFileSync(
          yamlPath,
          "policy:\n  allow_implicit_invocation: false\n",
          "utf8"
        );
      }
      patchedYaml = true;
    } else {
      const yamlTxt = fs.readFileSync(yamlPath, "utf8");
      let nextYaml = yamlTxt;
      if (/^([ \t]*allow_implicit_invocation:[ \t]*)true\b/m.test(yamlTxt)) {
        nextYaml = yamlTxt.replace(
          /^([ \t]*allow_implicit_invocation:[ \t]*)true\b/m,
          "$1false"
        );
      } else if (!/^[ \t]*allow_implicit_invocation:/m.test(yamlTxt)) {
        if (/^policy:[ \t]*$/m.test(yamlTxt)) {
          nextYaml = yamlTxt.replace(
            /^policy:[ \t]*$/m,
            "policy:\n  allow_implicit_invocation: false"
          );
        } else {
          nextYaml =
            yamlTxt.replace(/\s*$/, "") +
            "\n\npolicy:\n  allow_implicit_invocation: false\n";
        }
      }
      if (nextYaml !== yamlTxt) {
        if (!dryRun) {
          fs.writeFileSync(yamlPath, nextYaml, "utf8");
        }
        patchedYaml = true;
      }
    }

    if (patchedMd || patchedYaml) {
      patched.push(skill.name);
    }
  }
  return patched;
}

/**
 * Find symlinks inside sourceDir that point to external skill directories.
 */
export function findSourceSymlinks(sourceDir) {
  if (!fs.existsSync(sourceDir)) {
    return [];
  }
  const entries = fs
    .readdirSync(sourceDir, { withFileTypes: true })
    .sort((a, b) => a.name.localeCompare(b.name));

  const found = [];
  for (const entry of entries) {
    if (entry.name.startsWith(".")) continue;
    const linkPath = path.join(sourceDir, entry.name);
    let lstat;
    try {
      lstat = fs.lstatSync(linkPath);
    } catch {
      continue;
    }
    if (!lstat.isSymbolicLink()) continue;

    let resolvedTarget;
    try {
      resolvedTarget = fs.realpathSync(linkPath);
      if (!fs.statSync(resolvedTarget).isDirectory()) continue;
    } catch {
      continue;
    }

    if (fs.existsSync(path.join(resolvedTarget, "SKILL.md"))) {
      found.push({
        name: entry.name,
        linkPath,
        resolvedTarget,
      });
    }
  }
  return found;
}

/**
 * Materialize any symlinked skills inside sourceDir into real physical directories.
 * Useful after `npx skills add`, which creates symlinks in ~/.gemini/config/skills pointing to ~/.agents/skills.
 */
export function materializeSourceSymlinks(sourceDir, options = {}) {
  const { dryRun = false } = options;
  const symlinks = findSourceSymlinks(sourceDir);
  const materialized = [];

  for (const item of symlinks) {
    if (!dryRun) {
      const tmpDir = path.join(
        sourceDir,
        `.skill-sync-tmp-${item.name}-${process.pid}-${Date.now()}`
      );
      try {
        copyDirFiltered(item.resolvedTarget, tmpDir);
        fs.unlinkSync(item.linkPath);
        fs.renameSync(tmpDir, item.linkPath);
      } catch (err) {
        fs.rmSync(tmpDir, { recursive: true, force: true });
        throw err;
      }
    }
    materialized.push({
      name: item.name,
      previousTarget: item.resolvedTarget,
    });
  }

  return { materialized };
}

/**
 * Find real (non-symlink) skill directories installed by `npx skills add` in the lockfile's
 * staging directory (e.g. ~/.agents/skills) that are tracked in lockFile and need to be
 * adopted into sourceDir (SSOT).
 */
export function findLockfileStagingSkills(config) {
  if (!config?.lockFile || !config?.sourceDir) {
    return [];
  }
  const stagingDir = path.join(path.dirname(config.lockFile), "skills");
  if (!fs.existsSync(stagingDir)) {
    return [];
  }
  if (canonicalPath(stagingDir) === canonicalPath(config.sourceDir)) {
    return [];
  }

  const lock = loadLockFile(config.lockFile);
  const lockSkills = lock.skills || {};
  const entries = fs
    .readdirSync(stagingDir, { withFileTypes: true })
    .sort((a, b) => a.name.localeCompare(b.name));

  const found = [];
  for (const entry of entries) {
    if (entry.name.startsWith(".")) continue;
    if (!Object.prototype.hasOwnProperty.call(lockSkills, entry.name)) {
      continue;
    }

    const stagedPath = path.join(stagingDir, entry.name);
    let lstat;
    try {
      lstat = fs.lstatSync(stagedPath);
    } catch {
      continue;
    }
    if (lstat.isSymbolicLink() || !lstat.isDirectory()) continue;
    if (!fs.existsSync(path.join(stagedPath, "SKILL.md"))) continue;

    found.push({
      name: entry.name,
      stagedPath: fs.realpathSync(stagedPath),
    });
  }

  return found;
}

/**
 * Adopt real skill directories installed by `npx skills add` into ~/.agents/skills
 * (tracked in ~/.agents/.skill-lock.json) into sourceDir (~/.gemini/config/skills).
 * - New skills: copied into SSOT (`action: "added"`).
 * - Existing SSOT dir with identical content: kept as-is (`action: "linked"`), staging dir replaced with symlink.
 * - Existing SSOT dir with different content: skipped by default (`skippedConflicts`) to avoid overwriting newer
 *   or skillctl-managed SSOT copies; pass `{ force: true }` to replace atomically via backup-swap (`action: "updated"`).
 */
export function adoptLockfileSkillsIntoSource(config, options = {}) {
  const { dryRun = false, force = false } = options;
  const candidates = findLockfileStagingSkills(config);
  const adopted = [];
  const skippedConflicts = [];

  if (candidates.length === 0) {
    return { adopted, skippedConflicts };
  }

  if (!dryRun) {
    fs.mkdirSync(config.sourceDir, { recursive: true });
  }

  for (const item of candidates) {
    const destPath = path.join(config.sourceDir, item.name);
    const destLstat = (() => {
      try {
        return fs.lstatSync(destPath);
      } catch {
        return null;
      }
    })();

    if (destLstat) {
      const sameContent =
        !destLstat.isSymbolicLink() &&
        destLstat.isDirectory() &&
        hashDirectory(item.stagedPath) === hashDirectory(destPath);

      if (sameContent) {
        adopted.push({
          name: item.name,
          previousTarget: item.stagedPath,
          action: "linked",
        });
        continue;
      }

      if (!force) {
        skippedConflicts.push({
          name: item.name,
          stagedPath: item.stagedPath,
          destPath,
        });
        continue;
      }
    }

    if (!dryRun) {
      const nonce = `${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      const tmpDir = path.join(
        config.sourceDir,
        `.skill-sync-adopt-${item.name}-${nonce}`
      );
      const backupDir = path.join(
        config.sourceDir,
        `.skill-sync-backup-${item.name}-${nonce}`
      );
      let movedToBackup = false;
      try {
        copyDirFiltered(item.stagedPath, tmpDir);
        if (destLstat) {
          fs.renameSync(destPath, backupDir);
          movedToBackup = true;
        }
        fs.renameSync(tmpDir, destPath);
        if (movedToBackup) {
          fs.rmSync(backupDir, { recursive: true, force: true });
        }
      } catch (err) {
        if (movedToBackup && !fs.existsSync(destPath) && fs.existsSync(backupDir)) {
          try {
            fs.renameSync(backupDir, destPath);
          } catch {
            // best-effort rollback
          }
        }
        fs.rmSync(tmpDir, { recursive: true, force: true });
        throw err;
      }
    }

    adopted.push({
      name: item.name,
      previousTarget: item.stagedPath,
      action: destLstat ? "updated" : "added",
    });
  }

  return { adopted, skippedConflicts };
}

export function canonicalPath(inputPath) {
  const abs = path.resolve(inputPath);
  try {
    return fs.realpathSync(abs);
  } catch {
    const parent = path.dirname(abs);
    if (parent === abs) return abs;
    return path.join(canonicalPath(parent), path.basename(abs));
  }
}

export function syncHarness(harness, skills, sourceDir, state, options = {}) {
  const {
    dryRun = false,
    force = false,
    prune = true,
    replacePaths = new Set(),
  } = options;
  const result = {
    harness: harness.name,
    mode: harness.mode,
    targetDir: harness.targetDir,
    copied: [],
    replacedSymlink: [],
    updated: [],
    unchanged: [],
    symlinked: [],
    pruned: [],
    skippedUnmanaged: [],
  };

  if (
    harness.mode === "ssot" ||
    path.resolve(harness.targetDir) === path.resolve(sourceDir)
  ) {
    result.unchanged = skills.map((s) => s.name);
    return result;
  }

  if (!dryRun) {
    fs.mkdirSync(harness.targetDir, { recursive: true });
  }

  const targetKey = path.resolve(harness.targetDir);
  const prevManaged = state.targets[targetKey] || {};
  const nextManaged = { ...prevManaged };
  const sourceNames = new Set(skills.map((s) => s.name));

  for (const skill of skills) {
    const destPath = path.join(harness.targetDir, skill.name);
    const existsLstat = (() => {
      try {
        return fs.lstatSync(destPath);
      } catch {
        return null;
      }
    })();

    const isSourceSymlink = isSymlinkIntoSource(destPath, sourceDir);
    const isManaged = Object.prototype.hasOwnProperty.call(
      prevManaged,
      skill.name
    );

    if (harness.mode === "copy") {
      const srcHash = hashDirectory(skill.sourcePath);

      if (!existsLstat) {
        if (!dryRun) {
          copyDirFiltered(skill.sourcePath, destPath);
        }
        nextManaged[skill.name] = { hash: srcHash, mode: "copy" };
        result.copied.push(skill.name);
      } else if (isSourceSymlink) {
        if (!dryRun) {
          fs.unlinkSync(destPath);
          copyDirFiltered(skill.sourcePath, destPath);
        }
        nextManaged[skill.name] = { hash: srcHash, mode: "copy" };
        result.replacedSymlink.push(skill.name);
      } else if (isManaged || force) {
        const destIsDir = existsLstat.isDirectory();
        const destHash = destIsDir ? hashDirectory(destPath) : null;
        if (destHash === srcHash) {
          nextManaged[skill.name] = { hash: srcHash, mode: "copy" };
          result.unchanged.push(skill.name);
        } else {
          if (!dryRun) {
            fs.rmSync(destPath, { recursive: true, force: true });
            copyDirFiltered(skill.sourcePath, destPath);
          }
          nextManaged[skill.name] = { hash: srcHash, mode: "copy" };
          result.updated.push(skill.name);
        }
      } else {
        result.skippedUnmanaged.push(skill.name);
      }
    } else if (harness.mode === "symlink") {
      const canonicalTargetDir = canonicalPath(harness.targetDir);
      const canonicalSource = path.join(canonicalPath(sourceDir), skill.name);
      const relTarget = path.relative(canonicalTargetDir, canonicalSource);
      const destReal = (() => {
        if (!existsLstat) return null;
        try {
          return fs.realpathSync(destPath);
        } catch {
          return null;
        }
      })();
      const wasMaterializedFromHere = Boolean(
        destReal && replacePaths.has(destReal)
      );

      if (!existsLstat) {
        if (!dryRun) {
          fs.symlinkSync(relTarget, destPath, "dir");
        }
        nextManaged[skill.name] = { mode: "symlink", target: relTarget };
        result.symlinked.push(skill.name);
      } else if (isSourceSymlink) {
        const currentLink = fs.readlinkSync(destPath);
        if (destReal === canonicalSource && currentLink === relTarget) {
          nextManaged[skill.name] = { mode: "symlink", target: relTarget };
          result.unchanged.push(skill.name);
        } else {
          if (!dryRun) {
            fs.unlinkSync(destPath);
            fs.symlinkSync(relTarget, destPath, "dir");
          }
          nextManaged[skill.name] = { mode: "symlink", target: relTarget };
          result.symlinked.push(skill.name);
        }
      } else if (isManaged || force || wasMaterializedFromHere) {
        if (!dryRun) {
          fs.rmSync(destPath, { recursive: true, force: true });
          fs.symlinkSync(relTarget, destPath, "dir");
        }
        nextManaged[skill.name] = { mode: "symlink", target: relTarget };
        result.symlinked.push(skill.name);
      } else {
        result.skippedUnmanaged.push(skill.name);
      }
    }
  }

  if (prune) {
    for (const managedName of Object.keys(prevManaged)) {
      if (!sourceNames.has(managedName)) {
        const destPath = path.join(harness.targetDir, managedName);
        let exists = false;
        try {
          fs.lstatSync(destPath);
          exists = true;
        } catch {
          exists = false;
        }
        if (exists && !dryRun) {
          fs.rmSync(destPath, { recursive: true, force: true });
        }
        delete nextManaged[managedName];
        if (exists) {
          result.pruned.push(managedName);
        }
      }
    }
  }

  if (!dryRun) {
    state.targets[targetKey] = nextManaged;
  }

  return result;
}

export function inspectHarnessStatus(harness, skills, sourceDir, state) {
  const status = {
    harness: harness.name,
    mode: harness.mode,
    targetDir: harness.targetDir,
    synced: [],
    outdated: [],
    symlinksToSource: [],
    missing: [],
    unmanagedLocal: [],
  };

  if (
    harness.mode === "ssot" ||
    path.resolve(harness.targetDir) === path.resolve(sourceDir)
  ) {
    status.synced = skills.map((s) => s.name);
    return status;
  }

  const targetKey = path.resolve(harness.targetDir);
  const managed = state.targets[targetKey] || {};
  const sourceMap = new Map(skills.map((s) => [s.name, s]));

  for (const skill of skills) {
    const destPath = path.join(harness.targetDir, skill.name);
    let lstat = null;
    try {
      lstat = fs.lstatSync(destPath);
    } catch {
      lstat = null;
    }

    if (!lstat) {
      status.missing.push(skill.name);
    } else if (isSymlinkIntoSource(destPath, sourceDir)) {
      if (harness.mode === "symlink") {
        const canonicalTargetDir = canonicalPath(harness.targetDir);
        const canonicalSource = path.join(canonicalPath(sourceDir), skill.name);
        const relTarget = path.relative(canonicalTargetDir, canonicalSource);
        const currentReal = (() => {
          try {
            return fs.realpathSync(destPath);
          } catch {
            return null;
          }
        })();
        if (
          currentReal === canonicalSource &&
          fs.readlinkSync(destPath) === relTarget
        ) {
          status.synced.push(skill.name);
        } else {
          status.outdated.push(skill.name);
        }
      } else {
        status.symlinksToSource.push(skill.name);
      }
    } else if (lstat.isDirectory()) {
      if (harness.mode === "copy") {
        const srcHash = hashDirectory(skill.sourcePath);
        const destHash = hashDirectory(destPath);
        if (srcHash === destHash) {
          status.synced.push(skill.name);
        } else if (Object.prototype.hasOwnProperty.call(managed, skill.name)) {
          status.outdated.push(skill.name);
        } else {
          status.unmanagedLocal.push(skill.name);
        }
      } else if (Object.prototype.hasOwnProperty.call(managed, skill.name)) {
        status.outdated.push(skill.name);
      } else {
        status.unmanagedLocal.push(skill.name);
      }
    }
  }

  if (fs.existsSync(harness.targetDir)) {
    const entries = fs.readdirSync(harness.targetDir);
    for (const name of entries) {
      if (name.startsWith(".")) continue;
      if (!sourceMap.has(name)) {
        const fullPath = path.join(harness.targetDir, name);
        try {
          if (fs.statSync(fullPath).isDirectory()) {
            status.unmanagedLocal.push(name);
          }
        } catch {
          // ignore broken
        }
      }
    }
  }

  return status;
}

export function loadLockFile(lockFile) {
  if (!lockFile || !fs.existsSync(lockFile)) {
    return { skills: {} };
  }
  try {
    const parsed = JSON.parse(fs.readFileSync(lockFile, "utf8"));
    return { skills: parsed.skills || {} };
  } catch {
    return { skills: {} };
  }
}

export function loadManifest(manifestFile) {
  if (!fs.existsSync(manifestFile)) {
    return { version: 2, sources: [], localSkills: [] };
  }
  const parsed = JSON.parse(fs.readFileSync(manifestFile, "utf8"));
  return {
    version: parsed.version || 2,
    capturedAt: parsed.capturedAt || null,
    sources: Array.isArray(parsed.sources) ? parsed.sources : [],
    localSkills: Array.isArray(parsed.localSkills) ? parsed.localSkills : [],
  };
}

/**
 * Capture currently installed skills from sourceDir + lockFile:
 * - Remote-sourced skills -> grouped by repo into manifestFile (only selected skills)
 * - Unlisted local/private skills -> backed up into localSkillsDir (excluding secrets/caches)
 */
export function captureSkills(config, options = {}) {
  const { dryRun = false } = options;
  const skills = discoverSkills(config.sourceDir);
  const lock = loadLockFile(config.lockFile);
  const isExcluded = createExcludeMatcher(config.excludePatterns);

  const bySource = new Map();
  const localSkills = [];

  for (const skill of skills) {
    const lockEntry = lock.skills[skill.name];
    if (lockEntry && lockEntry.source) {
      if (!bySource.has(lockEntry.source)) {
        bySource.set(lockEntry.source, {
          source: lockEntry.source,
          ...(lockEntry.sourceUrl ? { sourceUrl: lockEntry.sourceUrl } : {}),
          skills: [],
        });
      }
      bySource.get(lockEntry.source).skills.push(skill.name);
    } else {
      localSkills.push(skill);
    }
  }

  const sources = [...bySource.values()]
    .map((entry) => ({
      ...entry,
      skills: [...entry.skills].sort((a, b) => a.localeCompare(b)),
    }))
    .sort((a, b) => a.source.localeCompare(b.source));

  const localNames = localSkills
    .map((s) => s.name)
    .sort((a, b) => a.localeCompare(b));

  const manifest = {
    version: 2,
    capturedAt: new Date().toISOString(),
    sources,
    localSkills: localNames,
  };

  const localBackup = {
    copied: [],
    updated: [],
    unchanged: [],
    pruned: [],
    excludedFiles: {},
  };

  if (!dryRun) {
    fs.mkdirSync(path.dirname(config.manifestFile), { recursive: true });
    fs.writeFileSync(
      config.manifestFile,
      JSON.stringify(manifest, null, 2) + "\n",
      "utf8"
    );
    fs.mkdirSync(config.localSkillsDir, { recursive: true });
  }

  const localNameSet = new Set(localNames);

  for (const skill of localSkills) {
    const destPath = path.join(config.localSkillsDir, skill.name);
    const srcHash = hashDirectory(skill.sourcePath, isExcluded);
    const exists = fs.existsSync(destPath);

    if (!exists) {
      if (!dryRun) {
        const excluded = copyDirFiltered(skill.sourcePath, destPath, isExcluded);
        if (excluded.length) localBackup.excludedFiles[skill.name] = excluded;
      }
      localBackup.copied.push(skill.name);
    } else {
      const destHash = hashDirectory(destPath, isExcluded);
      if (destHash === srcHash) {
        localBackup.unchanged.push(skill.name);
      } else {
        if (!dryRun) {
          fs.rmSync(destPath, { recursive: true, force: true });
          const excluded = copyDirFiltered(skill.sourcePath, destPath, isExcluded);
          if (excluded.length) localBackup.excludedFiles[skill.name] = excluded;
        }
        localBackup.updated.push(skill.name);
      }
    }
  }

  // Prune backed-up local skills that are no longer installed in sourceDir
  if (fs.existsSync(config.localSkillsDir)) {
    const existingBackups = fs
      .readdirSync(config.localSkillsDir, { withFileTypes: true })
      .sort((a, b) => a.name.localeCompare(b.name));

    for (const entry of existingBackups) {
      if (entry.name.startsWith(".")) continue;
      if (!localNameSet.has(entry.name)) {
        const full = path.join(config.localSkillsDir, entry.name);
        if (!dryRun) {
          fs.rmSync(full, { recursive: true, force: true });
        }
        localBackup.pruned.push(entry.name);
      }
    }
  }

  return { manifest, localBackup };
}

/**
 * Restore local private skills from localSkillsDir into sourceDir (~/.gemini/config/skills).
 */
export function restoreLocalSkills(config, manifest, options = {}) {
  const { dryRun = false } = options;
  const result = {
    restored: [],
    updated: [],
    unchanged: [],
    missingBackup: [],
  };

  if (!dryRun) {
    fs.mkdirSync(config.sourceDir, { recursive: true });
  }

  for (const name of manifest.localSkills || []) {
    const backupPath = path.join(config.localSkillsDir, name);
    if (!fs.existsSync(backupPath)) {
      result.missingBackup.push(name);
      continue;
    }

    const destPath = path.join(config.sourceDir, name);
    const srcHash = hashDirectory(backupPath);
    const existsLstat = (() => {
      try {
        return fs.lstatSync(destPath);
      } catch {
        return null;
      }
    })();

    if (!existsLstat) {
      if (!dryRun) {
        copyDirFiltered(backupPath, destPath);
      }
      result.restored.push(name);
    } else if (existsLstat.isDirectory()) {
      const destHash = hashDirectory(destPath);
      if (destHash === srcHash) {
        result.unchanged.push(name);
      } else {
        if (!dryRun) {
          fs.rmSync(destPath, { recursive: true, force: true });
          copyDirFiltered(backupPath, destPath);
        }
        result.updated.push(name);
      }
    } else {
      // Replace symlink or non-directory with real restored copy
      if (!dryRun) {
        fs.rmSync(destPath, { recursive: true, force: true });
        copyDirFiltered(backupPath, destPath);
      }
      result.updated.push(name);
    }
  }

  return result;
}

export function recordManifestSource(manifestFile, source) {
  const manifest = loadManifest(manifestFile);
  const existing = manifest.sources.find((item) => item.source === source);
  if (!existing) {
    manifest.sources.push({ source, skills: [] });
    manifest.sources.sort((a, b) => a.source.localeCompare(b.source));
  }
  manifest.capturedAt = new Date().toISOString();
  fs.mkdirSync(path.dirname(manifestFile), { recursive: true });
  fs.writeFileSync(manifestFile, JSON.stringify(manifest, null, 2) + "\n", "utf8");
}

function gitCommitAndPush(config) {
  const repoRootProc = spawnSync("git", ["rev-parse", "--show-toplevel"], {
    cwd: config.configDir,
    encoding: "utf8",
  });
  if (repoRootProc.status !== 0) {
    console.error("Failed to locate git repository root for --push.");
    process.exitCode = 1;
    return;
  }
  const repoRoot = repoRootProc.stdout.trim();
  const pathsToAdd = [config.manifestFile];
  if (fs.existsSync(config.localSkillsDir)) {
    pathsToAdd.push(config.localSkillsDir);
  }

  const addProc = spawnSync("git", ["add", ...pathsToAdd], {
    cwd: repoRoot,
    stdio: "inherit",
  });
  if (addProc.status !== 0) {
    process.exitCode = addProc.status || 1;
    return;
  }

  const diffProc = spawnSync("git", ["diff", "--cached", "--quiet"], {
    cwd: repoRoot,
  });
  if (diffProc.status === 0) {
    console.log("Git: no manifest/local-skills changes to commit.");
    return;
  }

  const commitProc = spawnSync(
    "git",
    ["commit", "-m", "chore(skill-sync): update manifest and local skills"],
    { cwd: repoRoot, stdio: "inherit" }
  );
  if (commitProc.status !== 0) {
    process.exitCode = commitProc.status || 1;
    return;
  }

  const pushProc = spawnSync("git", ["push"], {
    cwd: repoRoot,
    stdio: "inherit",
  });
  if (pushProc.status !== 0) {
    process.exitCode = pushProc.status || 1;
  }
}

function parseCliArgs(argv) {
  const args = [...argv];
  const command = args[0] && !args[0].startsWith("-") ? args.shift() : "sync";

  const options = {
    dryRun: false,
    force: false,
    prune: true,
    push: false,
    exact: false,
    skipRemote: false,
    skipLocal: false,
    harness: null,
    configPath: path.join(__dirname, "config.json"),
    rest: [],
  };

  if (command === "add") {
    for (let i = 0; i < args.length; i++) {
      if (args[i] === "--config" && args[i + 1]) {
        options.configPath = args[++i];
      } else if (args[i] === "--push") {
        options.push = true;
      } else {
        options.rest.push(args[i]);
      }
    }
    return { command, options };
  }

  for (let i = 0; i < args.length; i++) {
    const arg = args[i];
    if (arg === "--dry-run" || arg === "-n") {
      options.dryRun = true;
    } else if (arg === "--force" || arg === "-f") {
      options.force = true;
    } else if (arg === "--no-prune") {
      options.prune = false;
    } else if (arg === "--push") {
      options.push = true;
    } else if (arg.startsWith("--target=")) {
      options.target = arg.slice("--target=".length);
    } else if (arg === "--target") {
      options.target = args[++i] || "";
    } else if (arg === "--non-interactive") {
      options.nonInteractive = true;
      options.exact = true;
    } else if (arg === "--exact") {
      options.exact = true;
    } else if (arg === "--skip-remote") {
      options.skipRemote = true;
    } else if (arg === "--skip-local") {
      options.skipLocal = true;
    } else if (arg === "--harness" && args[i + 1]) {
      options.harness = args[++i];
    } else if (arg === "--config" && args[i + 1]) {
      options.configPath = args[++i];
    } else if (arg === "--help" || arg === "-h") {
      return { command: "help", options };
    } else {
      options.rest.push(arg);
    }
  }

  if ((options.target !== undefined || options.nonInteractive) &&
      (command !== "restore" || options.rest.length || options.harness ||
       (options.target !== undefined && options.target !== "codex"))) {
    console.error("Usage: skill-sync restore --non-interactive --target codex");
    process.exit(1);
  }
  return { command, options };
}

function printHelp() {
  console.log(`skill-sync — 以 Antigravity (~/.gemini/config/skills) 为唯一实体来源 (SSOT)，通过相对软链接一键同步多 Harness (Codex / DeepSeek / Claude Code / Cursor)

用法:
  skill-sync [sync] [--dry-run] [--force] [--no-prune] [--harness <name>] [--config <path>]
      以 ~/.gemini/config/skills 作为唯一实体来源：
      - 若 SSOT 目录中存在指向外部目录的软链接（如 npx skills add 产生），先将其转为实体目录
      - 执行防自动加载规则校验（manualOnly）
      - 向 ~/.agents/skills、~/.claude/skills、~/.cursor/skills 等其他 Harness 同步相对软链接

  skill-sync status [--harness <name>] [--config <path>]
      检查 SSOT 目录及各 Harness 的同步状态（已同步 / SSOT 内待转实体的软链接 / 缺失 / 过期 / 本地独立 skill）。

  skill-sync capture [--dry-run] [--push] [--config <path>]
      自动读取 ~/.gemini/config/skills/ 与 ~/.agents/.skill-lock.json 现状：
      - 外部 repo 的 skill：按仓库记录精确选中的 skill 列表到 skills-manifest.json
      - 本地私有 skill（不在 lockfile 中）：实体备份到 local-skills/（自动排除 .env/密钥/缓存）
      传入 --push 可一键 git commit 并推送到当前远程分支。

  skill-sync add <source> [npx skills add 额外参数...] [--push]
      交互式调用 npx skills add <source> 安装 skill，完成后自动执行 sync（转实体到 AGY + 软链接到各 Harness）+ capture。

  skill-sync restore --non-interactive --target codex [--dry-run] [--skip-remote] [--skip-local]
      按清单恢复到 ~/.agents/skills，不同步其他 Harness。--target codex 默认非交互。
      单独使用 --non-interactive 等同于 --exact。

  skill-sync restore [--exact] [--dry-run] [--skip-remote] [--skip-local] [--config <path>]
      换电脑快速恢复：
      - 默认交互式：外部 repo 逐个弹出 npx skills add 交互菜单（先提示上次选过哪些 skill），由你现场勾选
      - 传入 --exact：非交互精确恢复 manifest 中记录的全部外部 skill（适合直接让 AI/脚本一键对齐）
      - 本地私有 skill：从 local-skills/ 直接还原实体到 ~/.gemini/config/skills/
      - 最后自动执行 sync（含防自动加载规则校验）适配全部 Harness。

  skill-sync install-bin
      将本工具软链接到 ~/.local/bin/skill-sync，方便在任意目录直接运行。
`);
}

function runSyncCommand(config, options) {
  if (options.dryRun) {
    console.log("Mode: DRY RUN (no files will be modified)");
  }

  const targets = config.harnesses.filter(
    (h) => h.enabled && (!options.harness || h.name === options.harness)
  );

  if (targets.length === 0) {
    console.error("No matching enabled harnesses found in config.");
    process.exitCode = 1;
    return;
  }

  const { materialized } = materializeSourceSymlinks(config.sourceDir, {
    dryRun: options.dryRun,
  });

  const stagingDir = config.lockFile
    ? path.join(path.dirname(config.lockFile), "skills")
    : null;
  const stagingHandledByTargets = Boolean(
    stagingDir &&
      targets.some(
        (h) =>
          h.mode === "symlink" &&
          canonicalPath(h.targetDir) === canonicalPath(stagingDir)
      )
  );

  let adopted = [];
  let skippedConflicts = [];
  let skippedStagingBecauseFiltered = [];
  if (stagingHandledByTargets) {
    ({ adopted, skippedConflicts } = adoptLockfileSkillsIntoSource(config, {
      dryRun: options.dryRun,
      force: options.force,
    }));
  } else {
    skippedStagingBecauseFiltered = findLockfileStagingSkills(config);
  }

  const replacePaths = new Set([
    ...materialized.map((m) => m.previousTarget),
    ...adopted.map((a) => a.previousTarget),
  ]);

  let skills = discoverSkills(config.sourceDir);
  if (options.dryRun && adopted.length) {
    const existingNames = new Set(skills.map((s) => s.name));
    const virtualAdded = adopted
      .filter((a) => a.action === "added" && !existingNames.has(a.name))
      .map((a) => ({ name: a.name, sourcePath: a.previousTarget }));
    if (virtualAdded.length) {
      skills = [...skills, ...virtualAdded].sort((a, b) =>
        a.name.localeCompare(b.name)
      );
    }
  }

  const state = loadState(config.stateFile);

  console.log(`Source (SSOT): ${config.sourceDir} (${skills.length} skills)`);
  if (materialized.length) {
    console.log(
      `  Materialized SSOT symlinks -> real dirs (${materialized.length}): ${materialized.map((m) => m.name).join(", ")}`
    );
  }
  if (adopted.length) {
    console.log(
      `  Adopted lockfile skills into SSOT (${adopted.length}): ${adopted.map((a) => `${a.name} (${a.action})`).join(", ")}`
    );
  }
  if (skippedConflicts.length) {
    console.log(
      `  WARN Skipped staging conflicts (SSOT already exists with different content, use --force to overwrite) (${skippedConflicts.length}): ${skippedConflicts.map((c) => c.name).join(", ")}`
    );
  }
  if (skippedStagingBecauseFiltered.length) {
    console.log(
      `  Note: Skipped adopting ${skippedStagingBecauseFiltered.length} staging skill(s) because the staging harness is not in the selected targets (run without --harness to adopt): ${skippedStagingBecauseFiltered.map((s) => s.name).join(", ")}`
    );
  }

  const patchedManual = enforceManualOnlyInSource(skills, config.manualOnly, {
    dryRun: options.dryRun,
  });
  if (patchedManual.length) {
    console.log(
      `Enforced manual-only invocation (${patchedManual.length}): ${patchedManual.join(", ")}`
    );
  }

  for (const harness of targets) {
    const res = syncHarness(harness, skills, config.sourceDir, state, {
      ...options,
      replacePaths,
    });
    console.log(`\n[${res.harness}] (${res.mode}) -> ${res.targetDir}`);
    if (res.mode === "ssot") {
      console.log(`  SSOT physical tree: ${res.unchanged.length} skills ready`);
      continue;
    }
    if (res.replacedSymlink.length) {
      console.log(
        `  Replaced symlink -> real copy (${res.replacedSymlink.length}): ${res.replacedSymlink.join(", ")}`
      );
    }
    if (res.copied.length) {
      console.log(`  Copied new (${res.copied.length}): ${res.copied.join(", ")}`);
    }
    if (res.updated.length) {
      console.log(`  Updated (${res.updated.length}): ${res.updated.join(", ")}`);
    }
    if (res.symlinked.length) {
      console.log(`  Symlinked (${res.symlinked.length}): ${res.symlinked.join(", ")}`);
    }
    if (res.pruned.length) {
      console.log(`  Pruned removed (${res.pruned.length}): ${res.pruned.join(", ")}`);
    }
    if (res.skippedUnmanaged.length) {
      console.log(
        `  Skipped unmanaged local (${res.skippedUnmanaged.length}, use --force to overwrite): ${res.skippedUnmanaged.join(", ")}`
      );
    }
    console.log(`  Unchanged: ${res.unchanged.length}`);
  }

  if (!options.dryRun) {
    saveState(config.stateFile, state);
    console.log(`\nState saved: ${config.stateFile}`);
  }
}

function runStatusCommand(config, options) {
  const skills = discoverSkills(config.sourceDir);
  const sourceSymlinks = findSourceSymlinks(config.sourceDir);
  const stagingSkills = findLockfileStagingSkills(config);
  const state = loadState(config.stateFile);

  console.log(`Source (SSOT): ${config.sourceDir} (${skills.length} skills)`);
  if (sourceSymlinks.length) {
    console.log(
      `  WARN Symlinks in SSOT (will materialize to real dirs on sync) (${sourceSymlinks.length}): ${sourceSymlinks.map((s) => s.name).join(", ")}`
    );
  }
  if (stagingSkills.length) {
    console.log(
      `  WARN Lockfile skills in staging dir (will adopt into SSOT on sync) (${stagingSkills.length}): ${stagingSkills.map((s) => s.name).join(", ")}`
    );
  }

  const targets = config.harnesses.filter(
    (h) => h.enabled && (!options.harness || h.name === options.harness)
  );

  for (const harness of targets) {
    const st = inspectHarnessStatus(harness, skills, config.sourceDir, state);
    console.log(`\n[${st.harness}] (${st.mode}) -> ${st.targetDir}`);
    console.log(`  Synced: ${st.synced.length}`);
    if (st.symlinksToSource.length) {
      console.log(
        `  WARN Symlinks to source (need sync -> copy) (${st.symlinksToSource.length}): ${st.symlinksToSource.join(", ")}`
      );
    }
    if (st.missing.length) {
      console.log(`  Missing (${st.missing.length}): ${st.missing.join(", ")}`);
    }
    if (st.outdated.length) {
      console.log(`  Outdated (${st.outdated.length}): ${st.outdated.join(", ")}`);
    }
    if (st.unmanagedLocal.length) {
      console.log(
        `  Local unmanaged (preserved) (${st.unmanagedLocal.length}): ${st.unmanagedLocal.join(", ")}`
      );
    }
  }
}

function runCaptureCommand(config, options) {
  if (options.dryRun) {
    console.log("Mode: DRY RUN (no files will be modified)");
  }
  const { manifest, localBackup } = captureSkills(config, {
    dryRun: options.dryRun,
  });

  console.log(`Manifest: ${config.manifestFile}`);
  console.log(`Remote sources (${manifest.sources.length}):`);
  for (const src of manifest.sources) {
    console.log(`  - ${src.source} (${src.skills.length}): ${src.skills.join(", ")}`);
  }

  console.log(
    `\nLocal private skills (${manifest.localSkills.length}) -> ${config.localSkillsDir}`
  );
  if (localBackup.copied.length) {
    console.log(`  Backed up new (${localBackup.copied.length}): ${localBackup.copied.join(", ")}`);
  }
  if (localBackup.updated.length) {
    console.log(`  Updated (${localBackup.updated.length}): ${localBackup.updated.join(", ")}`);
  }
  if (localBackup.pruned.length) {
    console.log(`  Pruned removed (${localBackup.pruned.length}): ${localBackup.pruned.join(", ")}`);
  }
  console.log(`  Unchanged: ${localBackup.unchanged.length}`);

  const excludedEntries = Object.entries(localBackup.excludedFiles);
  if (excludedEntries.length) {
    console.log("  Excluded sensitive/cache files:");
    for (const [skillName, files] of excludedEntries) {
      console.log(`    - ${skillName}: ${files.join(", ")}`);
    }
  }

  if (options.dryRun) return;

  if (options.push) {
    console.log("\nCommitting and pushing manifest & local-skills...");
    gitCommitAndPush(config);
  } else {
    console.log(
      '\nTip: review with "git status" and commit/push, or re-run with --push.'
    );
  }
}

function runAddCommand(config, options) {
  if (options.rest.length === 0) {
    console.error("Usage: skill-sync add <source> [extra npx skills add args...] [--push]");
    process.exitCode = 1;
    return;
  }

  console.log(`Running: npx skills add ${options.rest.join(" ")}`);
  const proc = spawnSync("npx", ["skills", "add", ...options.rest], {
    stdio: "inherit",
  });

  if (proc.status !== 0) {
    console.error(`npx skills add exited with code ${proc.status}`);
    process.exitCode = proc.status || 1;
    return;
  }

  console.log("\nSyncing skills to all enabled harnesses...\n");
  runSyncCommand(config, { ...options, dryRun: false, prune: true });

  console.log("\nCapturing updated manifest & local skills...\n");
  runCaptureCommand(config, { ...options, dryRun: false });
}

// Cloud restores use a private staging HOME: npx must never adopt or rewrite
// links managed by the desktop Antigravity sync.
function restoreCodex(config, manifest, options) {
  const target = path.join(os.homedir(), ".agents", "skills");
  const sources = options.skipRemote ? [] : manifest.sources;
  const local = options.skipLocal ? [] : manifest.localSkills;
  const names = new Set();
  const copies = new Map();
  const downloads = [];

  function select(name, from) {
    if (typeof name !== "string" || !/^[a-zA-Z0-9][a-zA-Z0-9._-]*$/.test(name) || names.has(name)) {
      throw new Error(`Invalid or duplicate skill: ${name}`);
    }
    names.add(name);
    if (from) {
      const dir = path.join(from, name);
      if (!fs.existsSync(path.join(dir, "SKILL.md"))) {
        throw new Error(`Missing skill backup: ${dir}`);
      }
      copies.set(name, dir);
    }
  }

  for (const { source, skills } of sources) {
    if (!source || source.startsWith("-") || !Array.isArray(skills) || !skills.length) {
      throw new Error(`Expected an explicit skill list for ${source}`);
    }
    const bundled = source === "backnotprop/pstack";
    for (const name of skills) {
      select(name, bundled ? path.resolve(__dirname, "../../skills") : null);
    }
    console.log(`${source} (${bundled ? "checkout" : "npx"}): ${skills.join(", ")}`);
    if (!bundled) downloads.push({ source, skills });
  }
  for (const name of local) select(name, config.localSkillsDir);
  console.log(`Local: ${local.join(", ")}\n[codex] ${names.size} skills -> ${target}`);
  for (const dir of [path.dirname(target), target, ...Array.from(names, n => path.join(target, n))]) {
    const stat = fs.lstatSync(dir, { throwIfNoEntry: false });
    if (stat && !stat.isDirectory()) throw new Error(`Refusing link or non-directory: ${dir}`);
  }
  if (options.dryRun || !names.size) return;

  const home = fs.mkdtempSync(path.join(os.tmpdir(), "skill-sync-codex-"));
  const stage = path.join(home, ".agents", "skills");
  try {
    for (const { source, skills } of downloads) {
      const args = ["-y", "skills@1.12.2", "add", source, "-g", "-a", "codex", "-s", ...skills, "-y"];
      const proc = spawnSync("npx", args, {
        cwd: home,
        env: { ...process.env, HOME: home, GIT_TERMINAL_PROMPT: "0", DISABLE_TELEMETRY: "1" },
        stdio: ["ignore", "inherit", "inherit"],
      });
      if (proc.error) throw proc.error;
      if (proc.status !== 0) throw new Error(`Install failed: ${source} (${proc.signal || proc.status})`);
    }
    for (const [name, from] of copies) copyDirFiltered(from, path.join(stage, name));
    const selected = Array.from(names, name => ({ name, sourcePath: path.join(stage, name) }));
    for (const { name, sourcePath } of selected) {
      if (!fs.existsSync(path.join(sourcePath, "SKILL.md"))) throw new Error(`Missing skill: ${name}`);
    }
    enforceManualOnlyInSource(selected, config.manualOnly);
    const result = restoreLocalSkills(
      { sourceDir: target, localSkillsDir: stage },
      { localSkills: [...names] }
    );
    console.log(`[codex] restored ${result.restored.length}, updated ${result.updated.length}, unchanged ${result.unchanged.length}`);
  } finally {
    fs.rmSync(home, { recursive: true, force: true });
  }
}

function runRestoreCommand(config, options) {
  if (!fs.existsSync(config.manifestFile)) {
    console.error(`Manifest file not found: ${config.manifestFile}`);
    process.exitCode = 1;
    return;
  }

  const manifest = loadManifest(config.manifestFile);
  if (options.dryRun) {
    console.log("Mode: DRY RUN (no files will be modified)");
  }

  if (options.target === "codex") {
    try {
      restoreCodex(config, manifest, options);
    } catch (error) {
      console.error(error.message);
      process.exitCode = 1;
    }
    return;
  }

  // 1. Remote sources (interactive per repo)
  if (!options.skipRemote) {
    const sources = manifest.sources || [];
    if (sources.length === 0) {
      console.log("No remote sources in manifest.");
    } else {
      console.log(
        `Restoring ${sources.length} remote repo(s) (${options.exact ? "non-interactive exact" : "interactive"}):\n`
      );
      for (let i = 0; i < sources.length; i++) {
        const item = sources[i];
        const skillList = Array.isArray(item.skills) ? item.skills : [];
        const prevList = skillList.length
          ? skillList.join(", ")
          : "(no skill list recorded)";
        console.log(`==> [${i + 1}/${sources.length}] ${item.source}`);
        console.log(`    Selected skills (${skillList.length}): ${prevList}`);

        const cliArgs = options.exact
          ? [
              "-y",
              "skills",
              "add",
              item.source,
              "-g",
              "-a",
              "antigravity",
              ...(skillList.length ? ["-s", ...skillList] : ["-s", "*"]),
              "-y",
            ]
          : ["skills", "add", item.source];

        if (options.dryRun) {
          console.log(`    Would run: npx ${cliArgs.join(" ")}\n`);
          continue;
        }
        const proc = spawnSync("npx", cliArgs, {
          stdio: "inherit",
        });
        if (proc.signal === "SIGINT") {
          console.error("\nRestore interrupted by user.");
          process.exitCode = 130;
          return;
        }
        if (proc.status !== 0) {
          console.error(
            `npx skills add ${item.source} exited with code ${proc.status}`
          );
          process.exitCode = proc.status || 1;
          return;
        }
        console.log("");
      }
    }
  }

  // 2. Local private skills
  if (!options.skipLocal) {
    const localRes = restoreLocalSkills(config, manifest, {
      dryRun: options.dryRun,
    });
    console.log(`Local private skills -> ${config.sourceDir}`);
    if (localRes.restored.length) {
      console.log(`  Restored new (${localRes.restored.length}): ${localRes.restored.join(", ")}`);
    }
    if (localRes.updated.length) {
      console.log(`  Updated (${localRes.updated.length}): ${localRes.updated.join(", ")}`);
    }
    if (localRes.missingBackup.length) {
      console.log(
        `  WARN Missing backup (${localRes.missingBackup.length}): ${localRes.missingBackup.join(", ")}`
      );
    }
    console.log(`  Unchanged: ${localRes.unchanged.length}`);
  }

  // 3. Final harness sync
  console.log("\nSyncing skills to all enabled harnesses...\n");
  runSyncCommand(config, { ...options, prune: true });
}

function runInstallBinCommand() {
  const binDir = path.join(os.homedir(), ".local", "bin");
  const linkPath = path.join(binDir, "skill-sync");
  fs.mkdirSync(binDir, { recursive: true });
  try {
    fs.unlinkSync(linkPath);
  } catch {
    // ignore if not present
  }
  fs.symlinkSync(__filename, linkPath);
  console.log(`Installed: ${linkPath} -> ${__filename}`);
  const pathEntries = (process.env.PATH || "").split(path.delimiter);
  if (!pathEntries.includes(binDir)) {
    console.log(`Note: add "${binDir}" to your PATH, e.g.:`);
    console.log(`  export PATH="$HOME/.local/bin:$PATH"`);
  }
}

const isMain =
  process.argv[1] &&
  fs.realpathSync(path.resolve(process.argv[1])) === fs.realpathSync(__filename);
if (isMain) {
  const { command, options } = parseCliArgs(process.argv.slice(2));
  if (command === "help") {
    printHelp();
  } else if (command === "install-bin") {
    runInstallBinCommand();
  } else {
    const config = loadConfig(options.configPath);
    if (command === "sync") {
      runSyncCommand(config, options);
    } else if (command === "status") {
      runStatusCommand(config, options);
    } else if (command === "capture") {
      runCaptureCommand(config, options);
    } else if (command === "add") {
      runAddCommand(config, options);
    } else if (command === "restore") {
      runRestoreCommand(config, options);
    } else {
      console.error(`Unknown command: ${command}\n`);
      printHelp();
      process.exitCode = 1;
    }
  }
}
