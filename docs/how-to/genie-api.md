---
type: how-to
title: "Genie agents from apps and agent tools"
description: "How to ask a Genie agent from an app or an agent tool with bricksmith.genie: Chat and Agent mode, follow-ups, streamed steps, the report's citations and the declared caller identity sent on every call."
resource: "src/bricksmith/genie/**"
timestamp: "2026-12-07T13:00:00-03:00"
audience: both
authority: current
---

# Genie agents from apps and agent tools

`bricksmith.genie.client` asks a Genie agent (formerly a Genie space) a question from Python, in either of the two
public modes:

- **Chat mode**: one question, one answer. Genie writes and runs a query, and the answer carries its text, the SQL and
  the executed statement. The client polls the message until it reaches `COMPLETED`, `FAILED` or `CANCELLED`.
- **Agent mode**: Genie plans, runs several queries and returns a report with inline citations. The answer streams
  over Server-Sent Events from `/api/2.0/genie/agents/{agent_id}/responses`. The Databricks SDK does not cover this
  endpoint yet, so the client calls the REST path through the SDK's authenticated `api_client`.

```bash
pip install 'bricksmith[genie]'      # the Databricks SDK; importing bricksmith.genie.client alone loads nothing heavy
```

## Ask a question

```python
from bricksmith.genie.client import CallerIdentity, connect

caller = CallerIdentity("service_principal", "sales-app")
genie = connect(caller, profile="free")

answer = genie.chat("<agent-id>", "Total orders last month?")
print(answer.status, answer.text, [q.sql for q in answer.queries])
follow_up = genie.chat("<agent-id>", "And by region?", conversation_id=answer.conversation_id)

report = genie.agent("<agent-id>", "Why did orders drop in March?", on_event=lambda e: print(e.type))
print(report.status, report.text)
for citation in report.citations:
    print(citation.number, citation.attachment_id, citation.url)
```

- `chat(..., on_step=...)` receives each status the message passes through (`ASKING_AI`, `EXECUTING_QUERY`, ...).
- `agent_events(...)` yields every streamed event as it arrives. `agent(...)` assembles them into an `AgentReport`
  with the report text, its citations, the steps (`reasoning`, `sql` with the statement, `sql_result`) and the error.
  The final `response.completed`, `response.incomplete` or `response.failed` payload wins over the streamed items.
  A stream that ends without one of those events is a `failed` report that says so.
- Pass `conversation_id` to follow up in either mode. Agent mode allows one response in progress per conversation;
  a second request gets the platform's HTTP 409.
- Both modes stop at `timeout` (default 600 s). Chat mode then answers `TIMEOUT`. Agent mode returns the report
  built so far as `failed`, with the reason.
- Every id is checked as one plain URL path segment before anything is sent.

`to_dict()` on an answer or a report gives the JSON shape the MCP tool returns.

## Caller identity

Every client is built with a `CallerIdentity`, and every request carries it as a User-Agent extra appended to the
SDK's own (`bricksmith-genie caller/<kind> label/<label>`). The workspace audit log records the user agent, so
calls can be attributed to the caller type and label when you analyze grants and cost.

| Kind | Use it when | Authenticate with |
| --- | --- | --- |
| `user` | an app answers a signed-in user | `connect(caller, host=..., token=<forwarded user token>)`; Genie runs as that user, under their Unity Catalog grants, and the Monitor tab shows them |
| `service_principal` | an app or job asks as itself | an explicit profile (or the app's own credentials) |
| `agent_tool` | an agent harness such as the MCP server | the harness's explicit profile |

The label is a plain name: letters, digits, `.`, `-` and `_`, at most 64 characters. An e-mail or free text is
refused, so no personal data goes into the tag. The public Genie APIs have no body field for an end-user claim, and
the client sends none. The end user is whoever the forwarded token belongs to. In a Databricks App, that token
comes from user authorization with the `genie` scope (header `x-forwarded-access-token`).

`connect` never falls back to a `DEFAULT` profile: pass a profile, or a host and a token.

## From an agent harness

The [read-only MCP server](mcp-server.md) exposes the same client as `genie_ask`, plus `genie_agents`,
`genie_last_benchmark` and `genie_usage`. It sends `CallerIdentity("agent_tool", <--genie-caller>)`.

## Limits

- Offline tests prove the request shapes, the stream assembly and the identity on every call. The live behavior
  over a workspace is proven by the Genie lifecycle proof, not here.
- The SDK's streaming response is read in 1 KiB chunks, so an event shows up once its bytes arrive. No event is lost
  or reordered.
- Agent mode prompts (`response.incomplete`, such as an MCP connector sign-in) are reported as `incomplete`. This
  client does not answer them.
