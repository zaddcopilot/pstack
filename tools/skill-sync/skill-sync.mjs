#!/usr/bin/env node

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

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
    sourceDir: resolveConfigPath(configDir, raw.sourceDir || "~/.agents/skills"),
    manifestFile: resolveConfigPath(
      configDir,
      raw.manifestFile || "./skills-manifest.json"
    ),
    stateFile: resolveConfigPath(
      configDir,
      raw.stateFile || "~/.config/skill-sync/state.json"
    ),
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

/**
 * Compute a deterministic content hash for a directory tree (dereferencing symlinks).
 */
export function hashDirectory(dirPath) {
  const hash = crypto.createHash("sha256");

  function walk(currentDir, relPrefix) {
    const entries = fs
      .readdirSync(currentDir, { withFileTypes: true })
      .sort((a, b) => a.name.localeCompare(b.name));

    for (const entry of entries) {
      if (entry.name === ".DS_Store") continue;
      const fullPath = path.join(currentDir, entry.name);
      const relPath = relPrefix ? `${relPrefix}/${entry.name}` : entry.name;

      let stat;
      try {
        stat = fs.statSync(fullPath);
      } catch {
        // Broken symlink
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
 * Recursively copy a directory, dereferencing symlinks and skipping .DS_Store.
 */
function copyDirClean(src, dest) {
  fs.cpSync(src, dest, {
    recursive: true,
    dereference: true,
    force: true,
    filter: (srcPath) => path.basename(srcPath) !== ".DS_Store",
  });
}

export function syncHarness(harness, skills, sourceDir, state, options = {}) {
  const { dryRun = false, force = false, prune = true } = options;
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

  if (harness.mode === "ssot" || path.resolve(harness.targetDir) === path.resolve(sourceDir)) {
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
    const existsLstat = fs.existsSync(destPath)
      ? fs.lstatSync(destPath)
      : (() => {
          try {
            return fs.lstatSync(destPath); // handles broken symlinks
          } catch {
            return null;
          }
        })();

    const isSourceSymlink = isSymlinkIntoSource(destPath, sourceDir);
    const isManaged = Object.prototype.hasOwnProperty.call(prevManaged, skill.name);

    if (harness.mode === "copy") {
      const srcHash = hashDirectory(skill.sourcePath);

      if (!existsLstat) {
        if (!dryRun) {
          copyDirClean(skill.sourcePath, destPath);
        }
        nextManaged[skill.name] = { hash: srcHash, mode: "copy" };
        result.copied.push(skill.name);
      } else if (isSourceSymlink) {
        if (!dryRun) {
          fs.unlinkSync(destPath);
          copyDirClean(skill.sourcePath, destPath);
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
            copyDirClean(skill.sourcePath, destPath);
          }
          nextManaged[skill.name] = { hash: srcHash, mode: "copy" };
          result.updated.push(skill.name);
        }
      } else {
        result.skippedUnmanaged.push(skill.name);
      }
    } else if (harness.mode === "symlink") {
      if (!existsLstat) {
        if (!dryRun) {
          fs.symlinkSync(skill.sourcePath, destPath, "dir");
        }
        nextManaged[skill.name] = { mode: "symlink" };
        result.symlinked.push(skill.name);
      } else if (isSourceSymlink) {
        const currentReal = (() => {
          try {
            return fs.realpathSync(destPath);
          } catch {
            return null;
          }
        })();
        if (currentReal === skill.sourcePath) {
          nextManaged[skill.name] = { mode: "symlink" };
          result.unchanged.push(skill.name);
        } else {
          if (!dryRun) {
            fs.unlinkSync(destPath);
            fs.symlinkSync(skill.sourcePath, destPath, "dir");
          }
          nextManaged[skill.name] = { mode: "symlink" };
          result.symlinked.push(skill.name);
        }
      } else if (isManaged || force) {
        if (!dryRun) {
          fs.rmSync(destPath, { recursive: true, force: true });
          fs.symlinkSync(skill.sourcePath, destPath, "dir");
        }
        nextManaged[skill.name] = { mode: "symlink" };
        result.symlinked.push(skill.name);
      } else {
        result.skippedUnmanaged.push(skill.name);
      }
    }
  }

  // Prune previously managed skills that are no longer in sourceDir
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

  if (harness.mode === "ssot" || path.resolve(harness.targetDir) === path.resolve(sourceDir)) {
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
        status.synced.push(skill.name);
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

export function recordManifestSource(manifestFile, source) {
  let manifest = { sources: [] };
  if (fs.existsSync(manifestFile)) {
    try {
      manifest = JSON.parse(fs.readFileSync(manifestFile, "utf8"));
      if (!Array.isArray(manifest.sources)) manifest.sources = [];
    } catch {
      manifest = { sources: [] };
    }
  }
  const existing = manifest.sources.find((item) => item.source === source);
  const now = new Date().toISOString();
  if (existing) {
    existing.updatedAt = now;
  } else {
    manifest.sources.push({ source, addedAt: now });
  }
  fs.mkdirSync(path.dirname(manifestFile), { recursive: true });
  fs.writeFileSync(manifestFile, JSON.stringify(manifest, null, 2) + "\n", "utf8");
}

function parseCliArgs(argv) {
  const args = [...argv];
  const command = args[0] && !args[0].startsWith("-") ? args.shift() : "sync";

  const options = {
    dryRun: false,
    force: false,
    prune: true,
    harness: null,
    configPath: path.join(__dirname, "config.json"),
    rest: [],
  };

  if (command === "add") {
    // Pass everything after `add` straight to `npx skills add` except `--config`
    for (let i = 0; i < args.length; i++) {
      if (args[i] === "--config" && args[i + 1]) {
        options.configPath = args[++i];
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

  return { command, options };
}

function printHelp() {
  console.log(`skill-sync — 统一管理 ~/.agents/skills 并一键适配多 Harness (Antigravity / Codex / DeepSeek)

用法:
  skill-sync [sync] [--dry-run] [--force] [--no-prune] [--harness <name>] [--config <path>]
      将 ~/.agents/skills 中的 skill 同步到所有已启用的 Harness。
      Antigravity 默认采用实体复制 (mode: copy)，自动把指向 ~/.agents/skills 的软链接替换为实体目录，
      且不会覆盖或删除目标目录中非托管的独立 skill（如 find-skills）。

  skill-sync status [--harness <name>] [--config <path>]
      检查各 Harness 的同步状态（已同步 / 需替换的软链接 / 缺失 / 过期 / 本地独立 skill）。

  skill-sync add <source> [npx skills add 额外参数...]
      先调用 npx skills add <source> 安装 skill，完成后自动执行 sync，并记录到 skills-manifest.json。

  skill-sync restore [--config <path>]
      按 skills-manifest.json 依次重新安装所有记录过的 skill 源，并自动同步。

  skill-sync install-bin
      将本工具软链接到 ~/.local/bin/skill-sync，方便在任意目录直接运行。
`);
}

function runSyncCommand(config, options) {
  const skills = discoverSkills(config.sourceDir);
  const state = loadState(config.stateFile);

  console.log(`Source (SSOT): ${config.sourceDir} (${skills.length} skills)`);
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

  for (const harness of targets) {
    const res = syncHarness(harness, skills, config.sourceDir, state, options);
    console.log(`\n[${res.harness}] (${res.mode}) -> ${res.targetDir}`);
    if (res.mode === "ssot") {
      console.log(`  SSOT direct read: ${res.unchanged.length} skills ready`);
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
  const state = loadState(config.stateFile);

  console.log(`Source (SSOT): ${config.sourceDir} (${skills.length} skills)`);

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

function runAddCommand(config, options) {
  if (options.rest.length === 0) {
    console.error("Usage: skill-sync add <source> [extra npx skills add args...]");
    process.exitCode = 1;
    return;
  }

  const source = options.rest[0];
  console.log(`Running: npx skills add ${options.rest.join(" ")}`);
  const proc = spawnSync("npx", ["skills", "add", ...options.rest], {
    stdio: "inherit",
  });

  if (proc.status !== 0) {
    console.error(`npx skills add exited with code ${proc.status}`);
    process.exitCode = proc.status || 1;
    return;
  }

  recordManifestSource(config.manifestFile, source);
  console.log(`\nRecorded "${source}" in ${config.manifestFile}`);
  console.log("Syncing skills to all enabled harnesses...\n");
  runSyncCommand(config, { ...options, dryRun: false, prune: true });
}

function runRestoreCommand(config, options) {
  if (!fs.existsSync(config.manifestFile)) {
    console.error(`Manifest file not found: ${config.manifestFile}`);
    process.exitCode = 1;
    return;
  }
  const manifest = JSON.parse(fs.readFileSync(config.manifestFile, "utf8"));
  const sources = manifest.sources || [];
  if (sources.length === 0) {
    console.log("Manifest has no sources to restore.");
    return;
  }

  for (const item of sources) {
    console.log(`\nRestoring: npx skills add ${item.source}`);
    const proc = spawnSync("npx", ["skills", "add", item.source], {
      stdio: "inherit",
    });
    if (proc.status !== 0) {
      console.error(`Failed restoring ${item.source} (exit ${proc.status})`);
      process.exitCode = proc.status || 1;
      return;
    }
  }

  console.log("\nSyncing skills to all enabled harnesses...\n");
  runSyncCommand(config, { ...options, dryRun: false, prune: true });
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
