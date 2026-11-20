# Project brief

## Purpose and audience
Pega Developer Handyman is a proposed independent toolkit for Pega developers and testers. It should reduce small, repeated development chores through focused local helpers. It is not an official Pega product, a replacement for Dev Studio, a new test engine or a production automation agent.

## Problem we actually have
AI-assisted development can leave generated rule payloads, scripts, before-change snapshots, diagnostics and tests scattered across a workspace root. That makes review and cleanup harder. This observed clutter is the reason to start with the workspace organizer, rather than build dozens of speculative tools at once.

## First release recommendation
A small command-line helper or script plus clear Antigravity/VS Code usage instructions. Choose one implementation runtime after checking the owner's OS and installed runtime with permission. Prefer the standard library if it meets the need. A VS Code extension, cloud service, GUI, Pega connection or upstream plugin change is unnecessary for the first useful version.

The organizer offers a safe place and naming convention for newly generated files. It can preview explicit organization requests without writing. It cannot force every AI client to use its paths or discover the semantic identity of arbitrary rule files.

## Scope rules
1. One tool first. The catalogue is optional future research.
2. Local-only processing, synthetic examples, no credentials or external uploads.
3. Existing project layouts and tool-required paths win over a new convention.
4. Preserve input bytes and supplied identity; do not rewrite rules.
5. No automatic scanning, moving, overwriting, cleanup or rollback.
6. Leave PR #41 and all other workspaces untouched.
7. Do not assume a dependency on infinity-ai-plugins or require any GitHub connection.

## Known versus proposed
Known from the owner's discussion: the separate folder starts empty; generated-file clutter is a real concern; the wider toolkit is intended for Pega developers and testers; PR #41 must stay untouched.

Proposed, awaiting the first plan: language/runtime, CLI shape, artifact root name, manifest schema, initial categories and exact first-release cut. Do not turn those recommendations into claims about an existing implementation.

Unverified: the owner's installed Antigravity version, OS, runtime, Pega version and any supported Pega export schemas. The first tool should not need Pega version-specific APIs. Do not request a Pega login to answer these questions.

## How to ask for decisions
Read the supplied files first and continue planning with labeled recommendations. Ask together for only decisions that affect the first implementation, such as OS/runtime availability and the preferred artifact root if no safe default is accepted. The full machine path need not be shared outside the owner's local agent session. Do not ask the owner to pick all future tools, a branding system or a hosting provider before starting.

## Success
The owner can open the new folder, give the agent one prompt and receive an accurate read-back plus a small build plan. After approval, the first helper can be demonstrated using synthetic files, with no overwrites and clear proof that preview mode changed nothing. Documentation describes exactly what is implemented and what remains a proposal.
