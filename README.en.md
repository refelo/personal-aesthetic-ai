# Personal Aesthetic AI

[中文](README.md) · [Agent instructions](AGENTS.md) · [Releases](https://github.com/refelo/personal-aesthetic-ai/releases)

Give your AI assistant a way to search your own visual references, read why you saved them, and use those details when planning a shoot, selecting photos or revising a design.

Say you remember a station photo but the note you wrote was “just missed each other.” Your assistant can search both phrases. When you say “the second one, just the turn of the head,” it can reopen that exact image and suggest a direction you can try at a different location.

## Send one link to your agent

```text
https://github.com/refelo/personal-aesthetic-ai
Read the README and AGENTS.md. Tell me what would help with this project.
Try it with the images I provide first. Ask before installing anything.
```

For a lasting setup, ask it to install just the main Skill in the current project and verify discovery. In a web chat, paste the [Skill text](skills/personal-aesthetic-ai/SKILL.md) alongside an image. No library, Python or extra account is required to try the method. Installing a Skill does not connect a library. Local search needs an agent with authorized access to your files.

## What's included

Four independent Markdown Skills: [creative decisions](skills/personal-aesthetic-ai/SKILL.md), [reference selection](skills/reference-selection/SKILL.md), [shoot planning](skills/shoot-planning/SKILL.md) and [photo review](skills/photo-review/SKILL.md). The Skills and detailed guides are in Chinese. You can ask your assistant to work in your language.

Optional, project-local tools:

- Search a [folder, Eagle or Billfish](docs/sources.md) by text. Folder search uses filenames, relative paths and project notes. Eagle and Billfish also support library tags and annotations. Billfish support is experimental and requires a static local copy with the originals.
- Find [similar images](docs/similarity.md) by palette and layout, use a local CLIP or Chinese CLIP model for semantic search, or explicitly opt into Voyage.
- Inspect numbered contact sheets, return to an image by content-bound ID and export an [offline gallery](docs/gallery.md).
- Keep your own words separate from [agent observations](docs/notes.md). Search [method cards, project notes and confirmed feedback](docs/knowledge.md).
- Find [video annotations](docs/moments.md) by time, distinguish source and recording clocks, and optionally retrieve an exact frame. Compare [Lightroom exports](docs/lightroom.md) and inspect supported XMP fields.

## For agents

Read [AGENTS.md](AGENTS.md) before installing. The standard-library installer supports project-scoped OpenCode, Codex and Claude Code Skills. We [tested discovery](https://github.com/refelo/personal-aesthetic-ai/actions/runs/52493445555) with OpenCode and Codex on Linux. For Claude Code we tested the files and configuration only. For an authorized, local checkout, preview a shared install with:

```sh
python -I -B install.py --project "PROJECT" --client shared
```

The preview writes nothing. Ask about optional author opinions on first setup; no answer keeps them off. Add `--apply` only for an authorized change. Use `--tools` if the user also needs the local CLI. Python 3.11+ runs text search without third-party dependencies. Pillow, the MCP SDK, FFmpeg and CLIP are optional. See [commands and MCP](docs/commands.md) and [contributing](CONTRIBUTING.md).

## Privacy and licensing

No automatic drive scans, image sharing or paid calls. Grant library access, image previews, network use and write-back separately. Local state lives in `.personal-aesthetic-ai/`. A remote assistant can still receive the output you share with it. Review exports before sharing.

Code, Skills and original documentation: [MIT](LICENSE). Five original sample cards: [CC BY 4.0](NOTICE.md). No personal library, model weights or third-party media are bundled.
