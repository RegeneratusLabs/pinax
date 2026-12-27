# Skills

A skill is prose instructions a manifest can attach to its agent: register,
routing and domain rules, never numbers or authority. Pinax injects a planned
stage agent's skill text into the field-report system prompt as a `DOMAIN SKILL`
block; the skill cannot authorise a number, an evidence id or a claim that is
not already in the packet.

## Tree and limits

- Location: `PINAX_SKILLS_DIR`, default `<root>/skills`.
- Layout: `<category>/<skill>/SKILL.md`, e.g. `soil/soil-amendment-engine/SKILL.md`.
- An agent manifest names the skill relatively (for example
  `"skill": "soil/soil-amendment-engine"`); missing or escaping skills raise
  `AgentError` at agent load.
- A skill file over 16,000 characters is refused at load; at most 12,000
  characters are injected. A case may carry at most three distinct skills;
  more are refused for that case and logged.
- Pinax never writes to the skills tree.

## Shipped skills

- [`soil/soil-amendment-engine/`](soil/soil-amendment-engine/) — MIT. A
  Pinax-first but portable skill for turning a soil certificate into a
  deterministic amendment program with `soilengine`. Its own
  [`README.md`](soil/soil-amendment-engine/README.md) covers use in other agent
  harnesses and the companion engine-tool contract.

## Using a skill in another agent harness

Each shipped skill directory is a self-contained unit (`SKILL.md`, `README.md`
and its `LICENSE`). Copy or link the directory into the target harness's skills
tree at the same `<category>/<skill>/` path and keep the licence with it.

The skill is prose only. For the soil skill the target harness must also expose
the separate deterministic [`soilengine`](https://github.com/RegeneratusLabs/soilengine)
as a tool (Pinax does this through its `soil.read` stage; other harnesses can
wrap the `soilengine.cli` JSON output or use an existing plugin tool). Never
replace that tool call with model arithmetic.
