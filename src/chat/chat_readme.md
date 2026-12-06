# Chat - the AI function (running in AWS lambda)

## Architecture
-> User sends request, goes through request.py
-> lambda starts with FastAPI app inside (app.py). App only handles from the CloudFront worker, all else gets a 403 Forbidden
-> core.py handles AI engineering (GraphRAG). Yields events to send to front end.
    --> Graph.py holds all the graph code and holds the graph in the lambda's memory. Intelligently refreshes/caches graph as required like front end
    --> Core sends url links for the user to investigate through links.py which sanitises links --> goes to harness
-> response events are streamed up through harness.py (harness is interface with front end --> puts events on rails so that only one response or error goes to user)

dummy_core.py is a temporary core.py used in building.

## Example events
The following is the output from the dummy core. It shows the structure of events.

```json
event: meta
data: {"conversationId":"c_test","messageId":"m_test","graphVersion":"20260101T000000Z-dfc9dc3c"}

event: status
data: {"label":"Thinking..."}

event: status
data: {"label":"Selecting..."}

event: delta
data: {"text":"I don't"}

event: delta
data: {"text":" know the answer to "}

event: delta
data: {"text":"that!"}

event: suggestions
data: {"items":["Try again?","This is another suggestion"]}

event: done
data: {"stopReason":"end","usage":{"inputTokens":42,"outputTokens":42}}
```