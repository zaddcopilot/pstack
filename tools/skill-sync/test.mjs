import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import {
  DEFAULT_EXCLUDE_PATTERNS,
  adoptLockfileSkillsIntoSource,
  captureSkills,
  discoverSkills,
  enforceManualOnlyInSource,
  findLockfileStagingSkills,
  findSourceSymlinks,
  inspectHarnessStatus,
  loadManifest,
  loadState,
  materializeSourceSymlinks,
  recordManifestSource,
  restoreLocalSkills,
  saveState,
  syncHarness,
} from "./skill-sync.mjs";

function makeTempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "skill-sync-test-"));
}

function writeSkill(baseDir, name, content, extraFiles = {}) {
  const dir = path.join(baseDir, name);
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, "SKILL.md"), content, "utf8");
  for (const [rel, body] of Object.entries(extraFiles)) {
    const full = path.join(dir, rel);
    fs.mkdirSync(path.dirname(full), { recursive: true });
    fs.writeFileSync(full, body, "utf8");
  }
  return dir;
}

test("replaces symlinks into sourceDir with real copies and preserves unmanaged local skills", () => {
  const root = makeTempDir();
  const sourceDir = path.join(root, "agents-skills");
  const targetDir = path.join(root, "gemini-skills");
  const stateFile = path.join(root, "state.json");
  fs.mkdirSync(sourceDir, { recursive: true });
  fs.mkdirSync(targetDir, { recursive: true });

  writeSkill(sourceDir, "in-your-own-words", "---\nname: in-your-own-words\n---\nRestate.", {
    "agents/openai.yaml": "policy:\n  allow_implicit_invocation: false\n",
  });
  writeSkill(sourceDir, "unslop", "---\nname: unslop\n---\nRemove slop.");

  const relTarget = path.relative(targetDir, path.join(sourceDir, "in-your-own-words"));
  fs.symlinkSync(relTarget, path.join(targetDir, "in-your-own-words"), "dir");

  writeSkill(targetDir, "find-skills", "---\nname: find-skills\n---\nLocal skill.");

  const harness = { name: "antigravity", targetDir, mode: "copy", enabled: true };
  const skills = discoverSkills(sourceDir);
  assert.equal(skills.length, 2);

  const state = loadState(stateFile);
  const before = inspectHarnessStatus(harness, skills, sourceDir, state);
  assert.deepEqual(before.symlinksToSource, ["in-your-own-words"]);
  assert.deepEqual(before.missing, ["unslop"]);
  assert.deepEqual(before.unmanagedLocal, ["find-skills"]);

  const dryRes = syncHarness(harness, skills, sourceDir, state, { dryRun: true });
  assert.deepEqual(dryRes.replacedSymlink, ["in-your-own-words"]);
  assert.deepEqual(dryRes.copied, ["unslop"]);
  assert.equal(fs.lstatSync(path.join(targetDir, "in-your-own-words")).isSymbolicLink(), true);
  assert.equal(fs.existsSync(path.join(targetDir, "unslop")), false);

  const res = syncHarness(harness, skills, sourceDir, state, { dryRun: false });
  saveState(stateFile, state);
  assert.deepEqual(res.replacedSymlink, ["in-your-own-words"]);
  assert.deepEqual(res.copied, ["unslop"]);

  const syncedStat = fs.lstatSync(path.join(targetDir, "in-your-own-words"));
  assert.equal(syncedStat.isSymbolicLink(), false);
  assert.equal(syncedStat.isDirectory(), true);
  assert.equal(
    fs.existsSync(path.join(targetDir, "in-your-own-words", "agents", "openai.yaml")),
    true
  );

  assert.equal(
    fs.readFileSync(path.join(targetDir, "find-skills", "SKILL.md"), "utf8"),
    "---\nname: find-skills\n---\nLocal skill."
  );

  const reloadedState = loadState(stateFile);
  const res2 = syncHarness(harness, skills, sourceDir, reloadedState, { dryRun: false });
  assert.deepEqual(res2.unchanged, ["in-your-own-words", "unslop"]);
  assert.deepEqual(res2.updated, []);
  assert.deepEqual(res2.copied, []);

  fs.writeFileSync(
    path.join(sourceDir, "in-your-own-words", "SKILL.md"),
    "---\nname: in-your-own-words\n---\nUpdated.",
    "utf8"
  );
  fs.rmSync(path.join(sourceDir, "unslop"), { recursive: true, force: true });

  const skillsAfter = discoverSkills(sourceDir);
  const res3 = syncHarness(harness, skillsAfter, sourceDir, reloadedState, {
    dryRun: false,
    prune: true,
  });
  assert.deepEqual(res3.updated, ["in-your-own-words"]);
  assert.deepEqual(res3.pruned, ["unslop"]);
  assert.equal(fs.existsSync(path.join(targetDir, "unslop")), false);
  assert.equal(fs.existsSync(path.join(targetDir, "find-skills")), true);
  assert.equal(
    fs.readFileSync(path.join(targetDir, "in-your-own-words", "SKILL.md"), "utf8"),
    "---\nname: in-your-own-words\n---\nUpdated."
  );

  fs.rmSync(root, { recursive: true, force: true });
});

test("skips unmanaged local directory with same name unless --force is set", () => {
  const root = makeTempDir();
  const sourceDir = path.join(root, "agents-skills");
  const targetDir = path.join(root, "gemini-skills");
  fs.mkdirSync(sourceDir, { recursive: true });
  fs.mkdirSync(targetDir, { recursive: true });

  writeSkill(sourceDir, "custom-skill", "From source");
  writeSkill(targetDir, "custom-skill", "Local hand-edited");

  const harness = { name: "antigravity", targetDir, mode: "copy", enabled: true };
  const skills = discoverSkills(sourceDir);
  const state = { targets: {} };

  const resSkip = syncHarness(harness, skills, sourceDir, state, { force: false });
  assert.deepEqual(resSkip.skippedUnmanaged, ["custom-skill"]);
  assert.equal(
    fs.readFileSync(path.join(targetDir, "custom-skill", "SKILL.md"), "utf8"),
    "Local hand-edited"
  );

  const resForce = syncHarness(harness, skills, sourceDir, state, { force: true });
  assert.deepEqual(resForce.updated, ["custom-skill"]);
  assert.equal(
    fs.readFileSync(path.join(targetDir, "custom-skill", "SKILL.md"), "utf8"),
    "From source"
  );

  fs.rmSync(root, { recursive: true, force: true });
});

test("captureSkills splits remote lockfile sources and local private skills while excluding secrets", () => {
  const root = makeTempDir();
  const sourceDir = path.join(root, "agents-skills");
  const cursorDir = path.join(root, "cursor-skills");
  const lockFile = path.join(root, ".skill-lock.json");
  const manifestFile = path.join(root, "skills-manifest.json");
  const localSkillsDir = path.join(root, "local-skills");
  fs.mkdirSync(sourceDir, { recursive: true });
  fs.mkdirSync(cursorDir, { recursive: true });

  // Remote-sourced skills
  writeSkill(sourceDir, "bro", "bro content");
  writeSkill(sourceDir, "in-your-own-words", "iyow content");
  writeSkill(sourceDir, "find-skills", "find-skills content");

  // Local private skill (direct dir) with sensitive/cache files that must be excluded
  writeSkill(sourceDir, "deep-research", "deep-research content", {
    ".env": "API_KEY=secret",
    ".env.local": "TOKEN=123",
    "private.key": "key-data",
    "credentials.json": "{}",
    "__pycache__/mod.pyc": "bytecode",
    "scripts/helper.py": "print('ok')\n",
  });

  // Local private skill via symlink (like a-share-daily-market-diary -> ~/.cursor/skills/...)
  const cursorSkill = writeSkill(cursorDir, "a-share-diary", "diary content");
  fs.symlinkSync(cursorSkill, path.join(sourceDir, "a-share-diary"), "dir");

  fs.writeFileSync(
    lockFile,
    JSON.stringify({
      version: 3,
      skills: {
        bro: { source: "backnotprop/pstack", sourceUrl: "https://github.com/backnotprop/pstack.git" },
        "in-your-own-words": { source: "backnotprop/pstack", sourceUrl: "https://github.com/backnotprop/pstack.git" },
        "find-skills": { source: "vercel-labs/skills", sourceUrl: "https://github.com/vercel-labs/skills.git" },
        "uninstalled-stale": { source: "someone/stale" },
      },
    }),
    "utf8"
  );

  const config = {
    sourceDir,
    lockFile,
    manifestFile,
    localSkillsDir,
    excludePatterns: DEFAULT_EXCLUDE_PATTERNS,
  };

  // Dry run should not create manifest or localSkillsDir
  const dry = captureSkills(config, { dryRun: true });
  assert.equal(fs.existsSync(manifestFile), false);
  assert.equal(fs.existsSync(localSkillsDir), false);
  assert.equal(dry.manifest.sources.length, 2);
  assert.deepEqual(dry.manifest.localSkills, ["a-share-diary", "deep-research"]);

  // Real capture
  const { manifest, localBackup } = captureSkills(config, { dryRun: false });
  assert.deepEqual(manifest.sources, [
    {
      source: "backnotprop/pstack",
      sourceUrl: "https://github.com/backnotprop/pstack.git",
      skills: ["bro", "in-your-own-words"],
    },
    {
      source: "vercel-labs/skills",
      sourceUrl: "https://github.com/vercel-labs/skills.git",
      skills: ["find-skills"],
    },
  ]);
  assert.deepEqual(manifest.localSkills, ["a-share-diary", "deep-research"]);
  assert.deepEqual(localBackup.copied, ["a-share-diary", "deep-research"]);

  // Symlinked local skill is backed up as real directory
  assert.equal(fs.lstatSync(path.join(localSkillsDir, "a-share-diary")).isSymbolicLink(), false);
  assert.equal(
    fs.readFileSync(path.join(localSkillsDir, "a-share-diary", "SKILL.md"), "utf8"),
    "diary content"
  );

  // Sensitive and cache files were excluded, safe script kept
  assert.equal(fs.existsSync(path.join(localSkillsDir, "deep-research", ".env")), false);
  assert.equal(fs.existsSync(path.join(localSkillsDir, "deep-research", ".env.local")), false);
  assert.equal(fs.existsSync(path.join(localSkillsDir, "deep-research", "private.key")), false);
  assert.equal(fs.existsSync(path.join(localSkillsDir, "deep-research", "credentials.json")), false);
  assert.equal(fs.existsSync(path.join(localSkillsDir, "deep-research", "__pycache__")), false);
  assert.equal(
    fs.readFileSync(path.join(localSkillsDir, "deep-research", "scripts", "helper.py"), "utf8"),
    "print('ok')\n"
  );

  // Restore local skills onto a fresh machine
  const freshSourceDir = path.join(root, "fresh-agents-skills");
  const loadedManifest = loadManifest(manifestFile);
  const restoreRes = restoreLocalSkills(
    { ...config, sourceDir: freshSourceDir },
    loadedManifest,
    { dryRun: false }
  );
  assert.deepEqual(restoreRes.restored, ["a-share-diary", "deep-research"]);
  assert.equal(
    fs.readFileSync(path.join(freshSourceDir, "a-share-diary", "SKILL.md"), "utf8"),
    "diary content"
  );

  // Idempotent second restore
  const restoreRes2 = restoreLocalSkills(
    { ...config, sourceDir: freshSourceDir },
    loadedManifest,
    { dryRun: false }
  );
  assert.deepEqual(restoreRes2.unchanged, ["a-share-diary", "deep-research"]);

  // Removing a local skill from sourceDir prunes it from localSkillsDir on next capture
  fs.unlinkSync(path.join(sourceDir, "a-share-diary"));
  const cap2 = captureSkills(config, { dryRun: false });
  assert.deepEqual(cap2.localBackup.pruned, ["a-share-diary"]);
  assert.equal(fs.existsSync(path.join(localSkillsDir, "a-share-diary")), false);

  fs.rmSync(root, { recursive: true, force: true });
});

test("enforceManualOnlyInSource patches missing flags and tightens triggers while respecting exempt", () => {
  const root = makeTempDir();
  const sourceDir = path.join(root, "agents-skills");
  fs.mkdirSync(sourceDir, { recursive: true });

  writeSkill(
    sourceDir,
    "external-skill",
    "---\nname: external-skill\ndescription: test\ntriggers: [user, model]\n---\nBody"
  );
  writeSkill(
    sourceDir,
    "exempt-skill",
    "---\nname: exempt-skill\ndescription: test\n---\nBody"
  );
  writeSkill(
    sourceDir,
    "existing-yaml-no-policy",
    "---\nname: existing-yaml-no-policy\ndescription: test\ndisable-model-invocation: true\n---\nBody",
    {
      "agents/openai.yaml": "interface:\n  display_name: Demo\n",
    }
  );
  writeSkill(
    sourceDir,
    "existing-yaml-true",
    "---\nname: existing-yaml-true\ndescription: test\ndisable-model-invocation: true\n---\nBody",
    {
      "agents/openai.yaml": "policy:\n  allow_implicit_invocation: true\n",
    }
  );

  const skills = discoverSkills(sourceDir);
  const patched = enforceManualOnlyInSource(skills, {
    enabled: true,
    exempt: ["exempt-skill"],
  });
  assert.deepEqual(patched, [
    "existing-yaml-no-policy",
    "existing-yaml-true",
    "external-skill",
  ]);

  const md = fs.readFileSync(path.join(sourceDir, "external-skill", "SKILL.md"), "utf8");
  assert.equal(md.includes("disable-model-invocation: true"), true);
  assert.equal(md.includes("triggers: [user]"), true);
  assert.equal(fs.existsSync(path.join(sourceDir, "external-skill", "agents", "openai.yaml")), true);

  const noPolicyYaml = fs.readFileSync(
    path.join(sourceDir, "existing-yaml-no-policy", "agents", "openai.yaml"),
    "utf8"
  );
  assert.equal(noPolicyYaml.includes("display_name: Demo"), true);
  assert.equal(noPolicyYaml.includes("allow_implicit_invocation: false"), true);

  const trueYaml = fs.readFileSync(
    path.join(sourceDir, "existing-yaml-true", "agents", "openai.yaml"),
    "utf8"
  );
  assert.equal(trueYaml.includes("allow_implicit_invocation: false"), true);
  assert.equal(trueYaml.includes("allow_implicit_invocation: true"), false);

  // Idempotent second run
  assert.deepEqual(
    enforceManualOnlyInSource(skills, { enabled: true, exempt: ["exempt-skill"] }),
    []
  );

  const exemptMd = fs.readFileSync(path.join(sourceDir, "exempt-skill", "SKILL.md"), "utf8");
  assert.equal(exemptMd.includes("disable-model-invocation"), false);
  assert.equal(fs.existsSync(path.join(sourceDir, "exempt-skill", "agents", "openai.yaml")), false);

  fs.rmSync(root, { recursive: true, force: true });
});

test("recordManifestSource deduplicates entries", () => {
  const root = makeTempDir();
  const manifestFile = path.join(root, "skills-manifest.json");
  recordManifestSource(manifestFile, "backnotprop/pstack");
  recordManifestSource(manifestFile, "backnotprop/pstack");
  recordManifestSource(manifestFile, "vercel-labs/skills");

  const parsed = JSON.parse(fs.readFileSync(manifestFile, "utf8"));
  assert.equal(parsed.sources.length, 2);
  assert.deepEqual(
    parsed.sources.map((s) => s.source),
    ["backnotprop/pstack", "vercel-labs/skills"]
  );

  fs.rmSync(root, { recursive: true, force: true });
});

test("Antigravity SSOT creates relative symlinks to other harnesses and materializes inbound symlinks", () => {
  const root = makeTempDir();
  const agyDir = path.join(root, ".gemini", "config", "skills");
  const agentsDir = path.join(root, ".agents", "skills");
  const claudeDir = path.join(root, ".claude", "skills");
  const stateFile = path.join(root, "state.json");
  fs.mkdirSync(agyDir, { recursive: true });
  fs.mkdirSync(agentsDir, { recursive: true });

  writeSkill(agyDir, "zd-mode", "---\nname: zd-mode\n---\nzd-mode body.");
  const installedInAgents = writeSkill(agentsDir, "bro", "---\nname: bro\n---\nbro body.");
  const inboundRel = path.relative(agyDir, installedInAgents);
  fs.symlinkSync(inboundRel, path.join(agyDir, "bro"), "dir");
  writeSkill(agentsDir, "local-only", "---\nname: local-only\n---\nkeep me.");

  assert.equal(findSourceSymlinks(agyDir).length, 1);
  assert.equal(findSourceSymlinks(agyDir)[0].name, "bro");

  const { materialized } = materializeSourceSymlinks(agyDir, { dryRun: false });
  assert.equal(materialized.length, 1);
  assert.equal(fs.lstatSync(path.join(agyDir, "bro")).isSymbolicLink(), false);
  assert.equal(fs.lstatSync(path.join(agyDir, "bro")).isDirectory(), true);

  const replacePaths = new Set(materialized.map((m) => m.previousTarget));
  const skills = discoverSkills(agyDir);
  const state = loadState(stateFile);

  const agentsHarness = { name: "agents", targetDir: agentsDir, mode: "symlink", enabled: true };
  const claudeHarness = { name: "claude", targetDir: claudeDir, mode: "symlink", enabled: true };

  const resAgents = syncHarness(agentsHarness, skills, agyDir, state, { dryRun: false, replacePaths });
  const resClaude = syncHarness(claudeHarness, skills, agyDir, state, { dryRun: false, replacePaths });
  saveState(stateFile, state);

  assert.deepEqual(resAgents.symlinked.sort(), ["bro", "zd-mode"]);
  assert.deepEqual(resClaude.symlinked.sort(), ["bro", "zd-mode"]);

  const broLink = path.join(agentsDir, "bro");
  assert.equal(fs.lstatSync(broLink).isSymbolicLink(), true);
  assert.equal(fs.readlinkSync(broLink), path.join("..", "..", ".gemini", "config", "skills", "bro"));
  assert.equal(fs.readFileSync(path.join(broLink, "SKILL.md"), "utf8"), "---\nname: bro\n---\nbro body.");

  const stAgents = inspectHarnessStatus(agentsHarness, skills, agyDir, state);
  assert.deepEqual(stAgents.synced.sort(), ["bro", "zd-mode"]);
  assert.deepEqual(stAgents.unmanagedLocal, ["local-only"]);

  fs.rmSync(root, { recursive: true, force: true });
});

test("adoptLockfileSkillsIntoSource ingests real dirs from ~/.agents/skills into SSOT and symlinks all harnesses", () => {
  const root = makeTempDir();
  const agyDir = path.join(root, ".gemini", "config", "skills");
  const agentsDir = path.join(root, ".agents", "skills");
  const claudeDir = path.join(root, ".claude", "skills");
  const lockFile = path.join(root, ".agents", ".skill-lock.json");
  const stateFile = path.join(root, "state.json");
  fs.mkdirSync(agyDir, { recursive: true });
  fs.mkdirSync(agentsDir, { recursive: true });

  // Simulate `npx skills add ... -g -a antigravity` installing real dirs in ~/.agents/skills + lockfile
  writeSkill(agentsDir, "architect", "---\nname: architect\n---\narchitect v1");
  writeSkill(agentsDir, "find-skills", "---\nname: find-skills\n---\nfind-skills v1");
  // Unmanaged local skill NOT in lockfile should be left alone
  writeSkill(agentsDir, "local-only", "---\nname: local-only\n---\nkeep me");

  fs.writeFileSync(
    lockFile,
    JSON.stringify({
      version: 3,
      skills: {
        architect: { source: "backnotprop/pstack" },
        "find-skills": { source: "vercel-labs/skills" },
      },
    }),
    "utf8"
  );

  const config = { sourceDir: agyDir, lockFile };

  // Discovery finds only the two lockfile-tracked real dirs
  const pending = findLockfileStagingSkills(config);
  assert.deepEqual(
    pending.map((p) => p.name),
    ["architect", "find-skills"]
  );

  // Dry run leaves filesystem untouched
  const dryRes = adoptLockfileSkillsIntoSource(config, { dryRun: true });
  assert.deepEqual(
    dryRes.adopted.map((a) => a.name),
    ["architect", "find-skills"]
  );
  assert.equal(fs.existsSync(path.join(agyDir, "architect")), false);

  // Real adoption moves/copies into SSOT and returns previousTarget for replacePaths
  const { adopted } = adoptLockfileSkillsIntoSource(config, { dryRun: false });
  assert.deepEqual(
    adopted.map((a) => ({ name: a.name, action: a.action })),
    [
      { name: "architect", action: "added" },
      { name: "find-skills", action: "added" },
    ]
  );
  assert.equal(fs.lstatSync(path.join(agyDir, "architect")).isDirectory(), true);
  assert.equal(fs.lstatSync(path.join(agyDir, "architect")).isSymbolicLink(), false);
  assert.equal(fs.existsSync(path.join(agyDir, "local-only")), false);

  const replacePaths = new Set(adopted.map((a) => a.previousTarget));
  const skills = discoverSkills(agyDir);
  const state = loadState(stateFile);
  const agentsHarness = { name: "agents", targetDir: agentsDir, mode: "symlink", enabled: true };
  const claudeHarness = { name: "claude", targetDir: claudeDir, mode: "symlink", enabled: true };

  const resAgents = syncHarness(agentsHarness, skills, agyDir, state, { dryRun: false, replacePaths });
  const resClaude = syncHarness(claudeHarness, skills, agyDir, state, { dryRun: false, replacePaths });
  saveState(stateFile, state);

  assert.deepEqual(resAgents.symlinked.sort(), ["architect", "find-skills"]);
  assert.deepEqual(resClaude.symlinked.sort(), ["architect", "find-skills"]);

  // ~/.agents/skills/architect is now a relative symlink back to SSOT; local-only is preserved
  const archLink = path.join(agentsDir, "architect");
  assert.equal(fs.lstatSync(archLink).isSymbolicLink(), true);
  assert.equal(fs.readlinkSync(archLink), path.join("..", "..", ".gemini", "config", "skills", "architect"));
  assert.equal(fs.lstatSync(path.join(agentsDir, "local-only")).isDirectory(), true);
  assert.equal(fs.lstatSync(path.join(agentsDir, "local-only")).isSymbolicLink(), false);

  // Idempotent: second call finds nothing to adopt because they are now symlinks
  assert.deepEqual(findLockfileStagingSkills(config), []);
  assert.deepEqual(adoptLockfileSkillsIntoSource(config, { dryRun: false }).adopted, []);

  // Re-installing an updated version into ~/.agents/skills:
  // Without force, existing SSOT dir with different content is protected (skippedConflicts)
  fs.unlinkSync(archLink);
  writeSkill(agentsDir, "architect", "---\nname: architect\n---\narchitect v2");
  const conflictRes = adoptLockfileSkillsIntoSource(config, { dryRun: false });
  assert.deepEqual(conflictRes.adopted, []);
  assert.deepEqual(
    conflictRes.skippedConflicts.map((c) => c.name),
    ["architect"]
  );
  assert.equal(
    fs.readFileSync(path.join(agyDir, "architect", "SKILL.md"), "utf8"),
    "---\nname: architect\n---\narchitect v1"
  );

  // With force: true, SSOT copy is replaced atomically
  const { adopted: adoptedUpdate, skippedConflicts: noConflicts } =
    adoptLockfileSkillsIntoSource(config, { dryRun: false, force: true });
  assert.deepEqual(noConflicts, []);
  assert.deepEqual(
    adoptedUpdate.map((a) => ({ name: a.name, action: a.action })),
    [{ name: "architect", action: "updated" }]
  );
  assert.equal(
    fs.readFileSync(path.join(agyDir, "architect", "SKILL.md"), "utf8"),
    "---\nname: architect\n---\narchitect v2"
  );

  // Identical content in staging and SSOT resolves with action: "linked" without needing force
  const linkedRes = adoptLockfileSkillsIntoSource(config, { dryRun: false });
  assert.deepEqual(linkedRes.skippedConflicts, []);
  assert.deepEqual(
    linkedRes.adopted.map((a) => ({ name: a.name, action: a.action })),
    [{ name: "architect", action: "linked" }]
  );

  fs.rmSync(root, { recursive: true, force: true });
});

function codexFixture(t) {
  const root = makeTempDir();
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const home = path.join(root, "home");
  const target = path.join(home, ".agents", "skills");
  const manifest = path.join(root, "skills-manifest.json");
  const config = path.join(root, "config.json");
  fs.writeFileSync(config, JSON.stringify({ manualOnly: { enabled: true } }));
  fs.writeFileSync(manifest, JSON.stringify({
    sources: [{ source: "backnotprop/pstack", skills: ["in-your-own-words"] }],
    localSkills: ["private"],
  }));
  const backup = writeSkill(path.join(root, "local-skills"), "private", "---\nname: private\n---\nhello");
  const run = (...args) => spawnSync(process.execPath, [
    fileURLToPath(new URL("./skill-sync.mjs", import.meta.url)),
    "restore", "--config", config, "--non-interactive", "--target", "codex", ...args,
  ], { env: { ...process.env, HOME: home, PATH: root }, encoding: "utf8" });
  return { root, home, target, manifest, backup, run };
}

test("Codex-only restore previews, updates and leaves other harnesses untouched", (t) => {
  const { home, target, backup, run } = codexFixture(t);
  const preview = run("--dry-run");
  assert.equal(preview.status, 0, preview.stderr);
  assert.equal(fs.existsSync(home), false);
  writeSkill(target, "other", "keep");
  const first = run();
  assert.equal(first.status, 0, first.stderr);
  assert.deepEqual(fs.readdirSync(home), [".agents"]);
  assert.deepEqual(fs.readdirSync(target).sort(), ["in-your-own-words", "other", "private"]);
  assert.match(run().stdout, /unchanged 2/);
  fs.appendFileSync(path.join(backup, "SKILL.md"), " updated");
  assert.match(run("--skip-remote").stdout, /updated 1/);
  const content = fs.readFileSync(path.join(target, "private/SKILL.md"), "utf8");
  assert.match(content, /disable-model-invocation: true/);
  assert.match(content, /hello updated/);
  assert.equal(fs.readFileSync(path.join(target, "other/SKILL.md"), "utf8"), "keep");
});

test("Codex-only restore fails before replacing linked or missing skills", (t) => {
  const { target, backup, run } = codexFixture(t);
  fs.mkdirSync(target, { recursive: true });
  const link = path.join(target, "private");
  fs.symlinkSync(backup, link);
  assert.notEqual(run().status, 0);
  assert.ok(fs.lstatSync(link).isSymbolicLink());
  fs.unlinkSync(link);
  fs.unlinkSync(path.join(backup, "SKILL.md"));
  assert.notEqual(run().status, 0);
  assert.notEqual(run("--target", "invalid").status, 0);
  assert.deepEqual(fs.readdirSync(target), []);
});

test("Codex-only downloads are isolated and incomplete results fail before installation", (t) => {
  const { root, target, manifest, run } = codexFixture(t);
  const save = skills => fs.writeFileSync(manifest, JSON.stringify({
    sources: [{ source: "example/repo", skills }], localSkills: ["private"],
  }));
  const npx = path.join(root, "npx");
  fs.writeFileSync(npx, `#!/bin/sh
set -eu
test "$4" = example/repo
test "$7" = codex
test "$9" = demo
test "$GIT_TERMINAL_PROMPT" = 0
/bin/mkdir -p "$HOME/.agents/skills/demo"
echo demo > "$HOME/.agents/skills/demo/SKILL.md"
`, { mode: 0o755 });
  for (const skills of [[], ["../outside"], ["demo", "missing"]]) {
    save(skills);
    assert.notEqual(run().status, 0);
    assert.equal(fs.existsSync(target), false);
  }
  save(["demo"]);
  const result = run("--skip-local");
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(fs.readdirSync(target), ["demo"]);
});
