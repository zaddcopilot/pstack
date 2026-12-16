import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import {
  discoverSkills,
  inspectHarnessStatus,
  loadState,
  recordManifestSource,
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

  // Two skills in SSOT
  writeSkill(sourceDir, "in-your-own-words", "---\nname: in-your-own-words\n---\nRestate.", {
    "agents/openai.yaml": "policy:\n  allow_implicit_invocation: false\n",
  });
  writeSkill(sourceDir, "unslop", "---\nname: unslop\n---\nRemove slop.");

  // Simulate npx skills add creating a relative symlink in ~/.gemini/config/skills
  const relTarget = path.relative(targetDir, path.join(sourceDir, "in-your-own-words"));
  fs.symlinkSync(relTarget, path.join(targetDir, "in-your-own-words"), "dir");

  // Simulate an independent local skill in ~/.gemini/config/skills (like find-skills)
  writeSkill(targetDir, "find-skills", "---\nname: find-skills\n---\nLocal skill.");

  const harness = { name: "antigravity", targetDir, mode: "copy", enabled: true };
  const skills = discoverSkills(sourceDir);
  assert.equal(skills.length, 2);

  // Status before sync should flag symlink and missing skill
  const state = loadState(stateFile);
  const before = inspectHarnessStatus(harness, skills, sourceDir, state);
  assert.deepEqual(before.symlinksToSource, ["in-your-own-words"]);
  assert.deepEqual(before.missing, ["unslop"]);
  assert.deepEqual(before.unmanagedLocal, ["find-skills"]);

  // Dry run must not mutate disk
  const dryRes = syncHarness(harness, skills, sourceDir, state, { dryRun: true });
  assert.deepEqual(dryRes.replacedSymlink, ["in-your-own-words"]);
  assert.deepEqual(dryRes.copied, ["unslop"]);
  assert.equal(fs.lstatSync(path.join(targetDir, "in-your-own-words")).isSymbolicLink(), true);
  assert.equal(fs.existsSync(path.join(targetDir, "unslop")), false);

  // Real sync
  const res = syncHarness(harness, skills, sourceDir, state, { dryRun: false });
  saveState(stateFile, state);
  assert.deepEqual(res.replacedSymlink, ["in-your-own-words"]);
  assert.deepEqual(res.copied, ["unslop"]);

  // Verify real directory copy (not symlink) and nested files
  const syncedStat = fs.lstatSync(path.join(targetDir, "in-your-own-words"));
  assert.equal(syncedStat.isSymbolicLink(), false);
  assert.equal(syncedStat.isDirectory(), true);
  assert.equal(
    fs.existsSync(path.join(targetDir, "in-your-own-words", "agents", "openai.yaml")),
    true
  );

  // Unmanaged local skill untouched
  assert.equal(
    fs.readFileSync(path.join(targetDir, "find-skills", "SKILL.md"), "utf8"),
    "---\nname: find-skills\n---\nLocal skill."
  );

  // Re-running sync is idempotent
  const reloadedState = loadState(stateFile);
  const res2 = syncHarness(harness, skills, sourceDir, reloadedState, { dryRun: false });
  assert.deepEqual(res2.unchanged, ["in-your-own-words", "unslop"]);
  assert.deepEqual(res2.updated, []);
  assert.deepEqual(res2.copied, []);

  // Updating source skill triggers update; removing source skill prunes managed copy only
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
