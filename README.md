# Persona

Persona is a personal AI agent that builds a persona of a user from their own online accounts. The user connects their accounts once, subagents read each site in a cloud browser, and what they learn is stored as events and traits.

This repo holds the skeleton build. The design, the ten build steps and the open decisions live in the build spec:
https://claude.ai/artifact/5deYzCRSiNeqmrk8s8F9QT

## Status

Step 1 of 10: set up.

## Setup

1. Copy `.env.example` to `.env`.
2. Fill in the keys. `.env` is git-ignored and is never committed.

## Ground rules

- No secrets in the repo, in logs, or in anything a model can read.
- Login exports (CSV files of passwords) never enter the repo. All `.csv` files are git-ignored for that reason.
- The agent is read-only. It navigates and reads, and never buys, cancels, edits or submits.
- A site that blocks the agent is written to the danger ledger and is not retried.
