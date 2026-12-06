"""The chat back end (contract part 6): a FastAPI app run on AWS Lambda behind the site's Worker.

    app.py       HTTP: origin secret, body limits, request -> ChatTurn, the SSE response
    request.py   validates the request body (contract 6.1, 6.6 #6 and #8)
    graph.py     the live graph, fetched like the browser does (latest.json, then the version)
    harness.py   runs one turn: meta, the core's events made safe, pings, done / error
    links.py     holds back unfinished links and drops ids the graph doesn't have (6.6 #3)
    events.py    what a core yields (plain objects) and how they become SSE
    core.py      the ChatCore interface: the seam between this back end and the AI

Only the standard library, FastAPI and ``src.graph_contract``: nothing from the data pipeline,
so the Lambda package stays small.
"""
