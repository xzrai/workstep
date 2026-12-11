<div align="center">

<img src="apps/web/src/assets/hero.svg" width="96" alt="WorkStep brand mark">

# WorkStep

### Let AI develop in steps. Keep key decisions in your hands.

WorkStep is an AI development workspace for individual developers and small teams. Connect coding tools like Codex and Claude Code into reusable steps for planning, implementation, testing, and review.

[Website](https://workstep.me) · [Download](https://github.com/xzrai/workstep/releases/latest) · [User manual](https://xzrai.github.io/workstep/#docs) · [Developer docs](docs/README.md) · [简体中文](README.zh-CN.md)

[![CI](https://github.com/xzrai/workstep/actions/workflows/ci.yml/badge.svg)](https://github.com/xzrai/workstep/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/xzrai/workstep?display_name=tag&style=flat-square)](https://github.com/xzrai/workstep/releases/latest)
[![License](https://img.shields.io/github/license/xzrai/workstep?style=flat-square)](LICENSE)
![Local First](https://img.shields.io/badge/local--first-yes-22c55e?style=flat-square)
![Desktop](https://img.shields.io/badge/desktop-macOS%20ARM64%2Fx64%20%7C%20Windows%20x64%20%7C%20Linux%20x64-2563eb?style=flat-square)
![Status](https://img.shields.io/badge/status-early%20access-f59e0b?style=flat-square)
**Download:** [macOS Apple Silicon](https://github.com/xzrai/workstep/releases/latest/download/WorkStep-macos-arm64.dmg) · [macOS Intel](https://github.com/xzrai/workstep/releases/latest/download/WorkStep-macos-x64.dmg) · [Windows x64](https://github.com/xzrai/workstep/releases/latest/download/WorkStep-windows-x64.exe) · [Linux x64](https://github.com/xzrai/workstep/releases/latest/download/WorkStep-linux-x64.AppImage)

Free & open source (Apache-2.0) · Local-first · Early access, unsigned builds

- **Multi-agent by step** — every step picks its own engine (Codex, Claude Code, OpenCode, …); outputs flow to the next step, and steps can run in parallel.
- **Human checkpoints** — pause any step for review: approve, send back for rework, or stop. Key decisions stay yours.
- **Reusable workflows** — save a pipeline once (analyze → implement → test → review) and rerun it on the next task without re-briefing.

[![Workflow canvas connecting requirements analysis to task execution with Markdown inputs and outputs](apps/landing/src/manual/screenshots/starter-workflow-canvas.jpg)](apps/landing/src/manual/screenshots/starter-workflow-canvas.jpg)

</div>

## What can you do with it?

For example, to add search to an existing project, configure a workflow like this:

1. **Analyze requirements**: define the search scope and constraints, then produce an implementation plan.
2. **Implement the feature**: change the code according to the plan and explain which files changed.
3. **Run tests**: execute the agreed test commands and record results and outstanding issues.
4. **Review changes**: inspect the code and test results. With manual review enabled, approve the step or provide feedback for rework.

This is a workflow design example; actual results need checking. WorkStep connects steps, passes results, and records progress. Execution comes from the tools and models you configure. Steps can share one engine, so you do not need to install every tool.

Reuse the workflow for later tasks to reduce repeated briefing, manual handoffs, and progress checks.

## Download the desktop app (recommended)

Download the package for your system directly, then install and open WorkStep:

- **macOS Apple Silicon**: [ARM64 DMG](https://github.com/xzrai/workstep/releases/latest/download/WorkStep-macos-arm64.dmg)
- **macOS Intel**: [x64 DMG](https://github.com/xzrai/workstep/releases/latest/download/WorkStep-macos-x64.dmg)
- **Windows x64**: [NSIS installer](https://github.com/xzrai/workstep/releases/latest/download/WorkStep-windows-x64.exe)
- **Linux x64**: [AppImage](https://github.com/xzrai/workstep/releases/latest/download/WorkStep-linux-x64.AppImage)

ZIP builds and all other assets are on the [GitHub Releases](https://github.com/xzrai/workstep/releases/latest) page.

Desktop packages include the backend; no separate Python installation is required. Install an optional execution engine from the app when you are ready.

> Desktop packages are currently unsigned early-access builds. Windows SmartScreen or macOS Gatekeeper may show a first-run warning.

### What do you need for your first task?

1. Open **Settings → Execution engines** and install one engine, such as Codex SDK or Claude Agent SDK. An engine is the AI program that reads files, changes code, and calls tools. You can install it through the interface.
2. Configure authentication and a model service as required by the engine, test it, and save your execution defaults. Installing WorkStep or an engine does not provide model accounts or credentials. Model service fees follow your chosen provider’s terms.
3. Add a project, use onboarding to create the two-step analysis and execution example, then create and start a task.
4. Begin with an easy-to-check task, such as reading demo materials and generating a usage guide. Inspect the files before using the workflow on your own development project.

Follow the [setup guide](https://xzrai.github.io/workstep/#docs/getting-started) and [first-task walkthrough](https://xzrai.github.io/workstep/#docs/first-task) for detailed steps. Local standalone use does not require gateway login; external model services still require their own authentication.

## See it in action

Real screenshots from the isolated demo project used in the user manual (interface shown in Chinese). The demo uses deterministic sample outputs to show an execution plan, its result, and the handoff between steps; it does not call a model service. Click an image to view it at full size. Follow the [user manual](https://xzrai.github.io/workstep/#docs) for detailed instructions.

### 1. Install an SDK engine

Open engine settings, choose an SDK engine, and use **Install & version** to download it. Configure authentication, test the connection, and select the default engine. SDKs are the recommended starting point.

[![Codex SDK installation, version selection, and connection test](apps/landing/src/manual/screenshots/sdk-install-version.jpg)](apps/landing/src/manual/screenshots/sdk-install-version.jpg)

### 2. Connect steps on the workflow canvas

Add steps and connect their inputs and outputs. This example passes a Markdown execution plan from **requirements analysis** to **task execution**; each step shows its engine.

[![Workflow canvas connecting requirements analysis to task execution with Markdown inputs and outputs](apps/landing/src/manual/screenshots/starter-workflow-canvas.jpg)](apps/landing/src/manual/screenshots/starter-workflow-canvas.jpg)

### 3. Run a task and inspect its results

Create a task with your requirements, then follow each step's progress and conversation. The completed example shows the execution plan and the execution result under their respective steps in the Artifacts tab.

[![Completed two-step demo task with generated Markdown artifacts](apps/landing/src/manual/screenshots/first-task-result.jpg)](apps/landing/src/manual/screenshots/first-task-result.jpg)

### 4. Review before continuing

Enable manual review on a step to wait for your decision. Inspect the output, add feedback, then approve and continue, request rework, complete the step, or stop the task.

[![Manual review controls with a review comment field and reject, approve, complete, and stop actions](apps/landing/src/manual/screenshots/task-review.jpg)](apps/landing/src/manual/screenshots/task-review.jpg)

## Core capabilities

| | Capability | What it gives you |
|---|---|---|
| 🎛️ | **Configure development steps** | Build sequential, parallel, review, and rework stages on a reusable workflow canvas. |
| 🤖 | **Choose AI coding tools** | Use CLI, SDK, ACP, and harness-based engines without redesigning the workflow around one vendor. |
| 👁️ | **Follow execution** | Follow streaming responses, tool calls, execution state, structured events, and step history. |
| 🛡️ | **Human control** | Approve sensitive tools, pause or stop work, resume sessions, and retry failed stages. |
| 💾 | **Local-first storage** | Keep project data, execution records, and artifacts on your device or infrastructure. |
| 🔁 | **Recoverable context** | Continue tasks and supported engine sessions after interruption or restart. |
| 📦 | **Web and desktop** | Run from source or use unsigned early-access packages for macOS Apple Silicon / macOS Intel, Windows x64, and Linux x64. |
| 🔗 | **Controlled collaboration** | Authorize remote access per project and device instead of uploading every project to a central service. |

## Engines, one workflow model

WorkStep currently integrates engines including:

`Codex CLI` · `Codex SDK` · `Claude Code` · `Claude Agent SDK` · `OpenCode` · `OpenClaw` · `Hermes ACP` · `Cursor SDK` · `Qoder SDK` · `DeepSeek Harness` · `Pydantic AI`

Choose and configure one to get started. Session recovery, approvals, and other capabilities vary by engine; see the [engine capability guide](docs/llm-engine-development-guide.md).

## Local-first by design

1. Project data and execution records stay on your machine, next to the project by default or in a configurable central location.
2. Engines execute through the local daemon; WorkStep does not silently copy projects into a hosted workspace.
3. Optional remote access is explicit, scoped to a project and device, and can be revoked by the project owner.

Local-first describes where WorkStep stores and orchestrates project data. External model providers and optional engines still follow their own network and data policies.

## Other ways to run (development and self-hosting)

### Run from source

Requirements: Python 3.11.5+, [uv](https://docs.astral.sh/uv/), Node.js 24 LTS, Yarn (available through Corepack), Bash, and `lsof`. For macOS / Linux; on Windows, use the desktop app or Docker.

```bash
git clone https://github.com/xzrai/workstep.git
cd workstep
./start.sh
```

The script installs dependencies and starts both services. Open <http://127.0.0.1:5173> and press `Ctrl+C` to stop. See the [development guide](docs/development.md) for more commands.

### Run with Docker

Install Docker and Docker Compose, then run:

```bash
git clone https://github.com/xzrai/workstep.git
cd workstep
docker compose -f docker-compose.yaml up -d --build workstep
```

After the build finishes, open <http://localhost:8755>. Configuration and engines persist in `./data/home`, and projects in `./data/projects`; use `/data/projects/<project-name>` when creating a project in the app. For older Compose versions, replace `docker compose` with `docker-compose`. See the [container guide](docs/container-runtime.md) for more options.

## Documentation

- [User manual — SDK setup, workflows, tasks, and troubleshooting](https://xzrai.github.io/workstep/#docs)
- [Product overview](docs/overview.md)
- [Architecture and data flow](docs/architecture.md)
- [Workflow execution](docs/workflow-engine-execution.md)
- [LLM engine development](docs/llm-engine-development-guide.md)
- [Desktop sandbox mode](docs/desktop-sandbox.md)
- [Development guide](docs/development.md)
- [Security policy](SECURITY.md)

## Community and contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request. Use [Issues](https://github.com/xzrai/workstep/issues) for reproducible bugs and actionable feature requests, and [Discussions](https://github.com/xzrai/workstep/discussions) for questions, ideas, and design exploration. Report security issues privately as described in [SECURITY.md](SECURITY.md).

## Star History

<a href="https://www.star-history.com/?repos=xzrai%2Fworkstep&amp;type=date&amp;legend=top-left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=xzrai/workstep&amp;type=date&amp;theme=dark&amp;legend=top-left" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=xzrai/workstep&amp;type=date&amp;legend=top-left" />
    <img alt="WorkStep GitHub star history" src="https://api.star-history.com/chart?repos=xzrai/workstep&amp;type=date&amp;legend=top-left" width="800" />
  </picture>
</a>

## License

WorkStep is licensed under the [Apache License 2.0](LICENSE). Optional third-party engines and services remain under their own terms; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
