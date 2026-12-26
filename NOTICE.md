# NOTICE

`hitlgate` is MIT licensed.

It contains code copied from two MIT-licensed projects, at the exact commits
listed below. Each borrowed file also carries a header comment naming its source,
commit and licence.

| File in `hitlgate` | Source repository | Source path | Commit | Licence |
|---|---|---|---|---|
| `hitlgate/core/jcs.py` | https://github.com/stand-sure-org/phlegyas | `phlegyas/jcs.py` | `de49cb3256905c8e1829d1023db0dda54edac0d6` | MIT |
| `hitlgate/core/sanitize.py` | https://github.com/stand-sure-org/phlegyas | `phlegyas/sanitize.py` | `de49cb3256905c8e1829d1023db0dda54edac0d6` | MIT |
| `hitlgate/core/logs.py` | https://github.com/nexteralabs/tg_gateway | `src/tg_gateway/core/security.py` | `9d2615a75d9122cf1f4fb826f01c61479ab57a7c` | MIT |

## What was adapted

- `core/jcs.py` — copied whole (RFC 8785 canonicalizer, 153 lines). Used to
  fingerprint an action so the same request canonicalises identically on every
  machine.
- `core/sanitize.py` — adapted to mask credential assignments and preserve descriptive approval targets.
- `core/logs.py` — only `TokenRedactingFilter` is copied, extended to cover Slack tokens and one-time URLs. `setup_secure_logging`
  was rewritten into `install_redaction(...loggers)`, which attaches the filter
  to named loggers instead of reconfiguring the root logger behind the caller's
  back.

## Upstream licence texts

Both projects are MIT licensed. The MIT terms are reproduced here for the
borrowed files:

```
MIT License

phlegyas — Copyright (c) 2025-2026 Christopher J. Anderson
tg_gateway — Copyright (c) 2026 Nextera Labs

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Repositories read but not copied

The following were read as design references only. No code was taken from them.
Full reasoning is in `notes/research.md`.

| Repository | Licence | Why not copied |
|---|---|---|
| `marketcalls/openalgo` | AGPL-3.0 | Copyleft. Design reference only: one-time tokens, `Messenger` protocol, deny-when-truncated rule. |
| `nodenova/leashd` | Apache-2.0 | No self-contained module survives extraction; approval logic is welded to a 171 KB engine. |
| `renl/proceed-mcp` | MIT | TypeScript. Used only to mirror MCP tool names. |
| `rugvedtech1/langgraph-external-hitl` | MIT | Outside the borrow window (2026-10-04); also a thin wrapper. |
| `nishantmodak/call-a-human-mcp` | Apache-2.0 | Outside the borrow window (2026-09-13). |
| `bountify-ai/approved` | MIT | Outside the borrow window (2026-10-01); hash-chain idea reimplemented. |
| `antx-code/openfeedback` | MIT | Rust; CLI shape only. |
| `iris-networks/loopgate` | MIT | Go; last push 2025-07-08. |
| `samirmhsnv/mcp-approval-gateway` | MIT | TypeScript; design confirmation only. |
| `johnuopini/secret-gate` | MIT | Go; ideas only. |
| `nnemirovsky/sluice` | MIT | Go; ideas only. |
| `ragleap/ragleap-core` | MIT | 11 MB application, not a reusable module. |

## Trademarks

Telegram is a trademark of Telegram FZ-LLC. This project is not affiliated with
or endorsed by Telegram. It talks to the public Bot API only.
