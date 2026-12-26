<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo/seihon-dark.svg">
  <img alt="seihon" src="assets/brand/logo/seihon.svg" width="380">
</picture>

# seihon

A standard library and Agent Skill for keeping software engineering documents at the right level of granularity across phases—and keeping domain terminology consistent from requirements to tests.

English | [日本語](README.md)

## What It Solves

When implementation details leak into requirements, physical table definitions creep into high-level design, or a domain concept is renamed across phases ("Member" in SRS, "User" in design, "Customer" in tests), specifications and code drift apart.

In Japanese AI-generated specifications, LLMs routinely mistranslate "SSOT" into the stiff buzzword *seihon* (正本), polluting the team's Ubiquitous Language. `seihon` takes that AI-ism ironically—to banish it by providing what a real specification standard ought to be.

`seihon` addresses both axes:

- **Vertical axis (Granularity boundaries)**: Defines what belongs in each engineering document, what must stay out, and what passes to the next phase across 21 document types (13 Waterfall, 6 Agile, 2 methodology-agnostic).
- **Horizontal axis (Ubiquitous Language)**: Provides a shared `glossary` document type and a deterministic checker (`check_glossary.py`) that extracts deprecated synonyms from your glossary and detects terminology drift in other documents.
- **Two-layer verification**: Combines deterministic Python checkers (headings with EN/JA aliases, phase-inappropriate vocabulary, empty traceability cells, and glossary violations) with qualitative rubrics for context-dependent judgment.

## Installation

### As an Agent Skill (Claude Code, Codex, Antigravity, etc.)

Install via [skills](https://github.com/vercel-labs/skills):

```bash
npx skills add MaryCache/seihon -g
```

This installs the `seihon` skill globally (`skills/seihon/SKILL.md` and its bundled principles, recipes, rubrics, and checkers). Omit `-g` to install only in the current project.

### Manual CLI Usage

Requires Python 3.10+ (standard library only, no external dependencies).

```bash
git clone https://github.com/MaryCache/seihon.git
cd seihon
python3 skills/seihon/scripts/check_doc.py path/to/doc.md srs
```

To also check for Ubiquitous Language synonym drift against your project glossary:

```bash
python3 skills/seihon/scripts/check_doc.py path/to/doc.md srs --glossary path/to/glossary.md --json
```

Exit codes: `0` when all applicable checks pass or skip (fail-open), `1` when one or more deviations are detected, and `2` on invalid arguments.

## Supported Document Types (21)

See [`skills/seihon/references/doc-types.md`](skills/seihon/references/doc-types.md) for the complete mapping of recipes, rubrics, required headings, and vocabulary rules.

- **Waterfall (13)**: `srs`, `data-design`, `external-design`, `architecture-design`, `nonfunctional-design`, `operations-design`, `detailed-design-data`, `detailed-design-process`, `test-strategy`, `test-plan`, `test-design-spec`, `test-case-spec`, `test-procedure-spec`
- **Agile (6)**: `user-story`, `acceptance-criteria`, `design-doc`, `adr`, `rfc`, `pr-faq`
- **Common (2)**: `implementation-plan`, `glossary`

## Repository Structure

```text
seihon/
├── skills/seihon/
│   ├── SKILL.md              Agent Skill hub (< 8 KB)
│   ├── references/           Document type index
│   ├── principles/           Methodology-agnostic invariants & responsibility map
│   ├── waterfall/            Waterfall recipes
│   ├── agile/                Agile recipes
│   ├── common/               Shared recipes (implementation-plan, glossary)
│   ├── rubric/               Qualitative review rubrics
│   └── scripts/              Deterministic Python checkers, heading schemas, vocab rules
├── tests/                    Pytest suite & fixtures
├── assets/                   Brand logos
├── CONTRIBUTING.md           Downstream synchronization guide
└── LICENSE                   MIT License
```

## Running Tests

```bash
python3 -m pytest tests/
```

## License

MIT License. See [LICENSE](LICENSE).
