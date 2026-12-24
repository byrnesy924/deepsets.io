# AI Engineering
This is currently a scratch pad / brainstorming for the AI Engineering component.

Roughly, the user will give a query into the chat. Then:
- Semantic search over the graph will return relevant nodes
- Other initial ideas include creating an free text analysis of each community at graph publishing - run semantic search over this
    - LightRAG or MS Global search
- Thinking step --> identify what information the LLM needs
- Tool step
    - Lots of this is probably covered in MS GraphRAG package


### Tool ideas
- search nodes
- search communities
- get artists
- get neighbors
- shortest path (find a path between two locations)
    - idea for a semantic path... if idea is like 'I like artist A because of X Y Z, who else would I like', find artist B and all artists connected or in between?
- suggest artists
    - Use something like a local pagerank to get good artists around an artist
    - This is a good idea --> Its called HippoRAG (genuis), see HippRAG 2

**MS GraphRAG Tools (just need a wrapper basically)**
- Local search
- Global search
- DRIFT search --> a community search
- Basic search (RAG search)

**To look into**
- Think-on-Graph
- Graph-CoT
- GNN-RAG
- PathRAG

Adding a knowledge base --> artist Bios (Scraped from RA or BR or something...) etc.

## Graph Chain-of-Thought (CoT) framework (Best in class for this)
[https://github.com/PeterGriffinJin/Graph-CoT?googsrc=ai-uk](Graph CoT)
Uses an iterative three step process to LLM answering.
1. Reasoning: LLMs propose what conclusion we can make with the current information and what further information is needed from the graph;
2. Interaction: LLMs generate the interactions needed to fetch information from the graph (e.g., finding the nodes, checking the neighbors, etc);
3. Execution: The requests from the interaction step are executed on the graph and the corresponding information is returned.
Then ask at the end - is the answer ready?

## PathRAG
[https://arxiv.org/abs/2502.14902](Path RAG paper)
May be able to add a PathRAG tool ontop of Graph CoT tools.

Makes searching the graph more efficient by using paths between points.
Normal GraphRAG return all the nodes that are relevant, or the top k nodes and their adjacent nodes. This is more intillegent by thinking 'What is the most relevant path' - i.e. like ToG
1. Get nodes
2. Get paths between relevant nodes
3. Intelligently prunes the paths based on a flow based algorithm
4. give those nodes to the LLM (This step needs some intelligent thinking)
    - This is interesting --> narrate the paths found 'A leads to B leads to C'
    - This is a very good idea --> DJ A placed track B by artist C.

From Medium: [Knowledge Graph](https://medium.com/@robertdennyson/pathrag-the-enterprise-knowledge-graph-roadmap-from-data-burden-to-corporate-wisdom-and-3d832ff24148)
1. Initialize Resources: Assign a unit of “resource” to each source node in a pair.
2. Propagate & Decay: Send resources along edges, penalizing longer hops via a decay rate γ (so shorter, stronger connections get higher scores).
3. Early Stopping: If a node’s received resource falls below a threshold θ, halt further propagation.
4. Score Paths: For each candidate path, compute the average resource flowing through its edges — this is the path’s reliability.
5. Select Top-M Paths: Keep only the most reliable trails in a global pool; discard the rest.

## Light RAG
Breaking documents into chunks --> not really relevant unless we start consuming text data and long documents.

## Think on Graph (ToG)
[https://arxiv.org/pdf/2307.07697](Think on Graph)
The other intellgient step compared to CoT is to evaluate what are the most promising reasoning paths
i.e.: the goal of each thinking step is 'what is the most relevant connected graph'
I proabably prefer the CoT framework --> we can use extra tools that are more graph relevant.

# Architecture
Our graph is a domain graph - real world entitied and the relationships between them.

## First idea:
0. DBs:
- Artist cards embedded offline with a description --> need a solution to build this from the set data
    - Location and time of set, main genres played, associated artists based on tracks played, top BPM and other metadata, years they were active in the database
    - Will need to come after metadata  
    - Store the embeddings in a .npy file and metadata in a SQL database
- Island cards embed descriptions of communities - as well as their ID, and nodes
- Edges in SQL database
- Sets in a SQL database

1. First retrieval
- basic LLM reads the user's query and context, then categories it into the following:
    - Global query - asking about the graph in general
    - Specific naming of an artist, song, genre, or date: Extract those key things to find, and find all edges and nodes that are relevant
    - Local query with structured contraints - asking about a specific genre, a year, a location etc.

Decides what inital tools to use:
- Vector search (good for global) for relevant nodes
- SQL queries for edges, nodes, sets

2. Retrieve data and give to the LLM

1.b Fuzzing technique: Use alias exact match first, then FTS5/BM25 or rapidfuzz on artist nodes


## Actual Implementation (2026-12-24)
0. Enrichment - TODO at a later stage
    - Get an LLM to both research free text write ups of sets and artists, and create dense free-text summaries that can speed up assessment and enrich the answer agent.
1. Triage
    - A triage agent reads the user's query and categorises it into the following categorys:
        - Global: A question about the whole graph
        - Entity: A question about a specific entity (A DJ or Artist)
        - Constrained: A question about a region on the graph - a set, a genre, a cluster of artists, connections between genres or Artists
        - Off topic: Not related to the graph, handle so that LLM wastage does not occur. In fact. TODO: Tell the user I only answer questions on this, and if they reach 5 cut off access the to LLM
    - The triage agent also picks retrieval steps. The initial retrieval can be any combination of:
        - Specific node search (`exact_artist_retrieval`): find an artist or DJ by the name the user typed. All in memory, no LLM. Tries an exact match (ignoring case) on the node id or label first; if that fails, falls back to rapidfuzz fuzzy matching on labels (score of at least 80 out of 100, best 5). Returns each match's id, label, score, island and degree. The other tools use the same lookup to turn a typed name into a node, so a misspelled name works everywhere.
        - Specific islands search (`get_island`): resolve the artist, read the island (community) number on its node, then return the island's size and its top 25 members ranked by degree. Says so if the artist is in no island.
        - Specific genre search (`genre_search`): genre is on the per-play records, not the graph's edges, so this filters the tracks in the set tracklists by genre (and optionally by set year). The genre is matched against the genres that exist: exact, then part of a genre ("garage" matches "Bassline / Garage / Grime"), then fuzzy. Returns top artists, top DJs and top islands by number of plays, which shows how islands and genres overlap. Only the scraped label exists, on about a third of tracks, and the result says so. TODO: enriched sets should include genre information (Discogs/Spotify genres, set write-ups) so this covers every track, plus the genres of whole sets and artists.
        - Specific set search (`get_sets`): resolve the DJ, then return their sets, newest first (max 10): date, genres, track count, URL. With `with_tracklists`, each set also lists its first 40 tracks (position, title, artist, genre). Needs the sets file; if it isn't loaded, the tool says so.
        - Vector DJ Search (`vector_search_only_djs`): A global search to match the user's query, but only on DJs. Skeleton only.
        - Vector Artist Search (`vector_search_artists`): A global search to match the user's query, but on all artists. Skeleton only.
        - Get Neighbors (`get_neighbours`): every link touching an artist, one entry per neighbour and link type, strongest first (max 25). Each says who played whose tracks: `out` = this artist played the neighbour's tracks, `in` = the neighbour played this artist's, `both` = collab/b2b.
        - Shortest path (`shortest_path`): the chain with the fewest hops between two artists (breadth-first search). Direction is ignored for reaching an artist, but each hop reports its real edge (type, direction, weight) so the answer can read "A played a track by B, who remixed C". Says so if either name is unknown or the two are not connected.
    - Steps run in the order the triage agent lists them (max 5). Results are given to the answer agent as data. A step with no tool yet returns a note and a failing step is logged and skipped; neither stops the turn.
2. Assessment (`AssessmentAgent`, built; runs only when triage planned retrieval steps)
    - An assessment agent looks at the data acquired, and decides on if it has enough to answer the user's query.
    - If it does, then we pass on to the answer agent.
    - If it doesnt, then we get a max of 3 more retrieval steps. The agent can also prune data from the context if it is not relevant.
    - It is one pass: it returns `enough`, a `reason`, the indexes to `drop`, and up to 3 `extra_steps`. The extra steps run once and the answer agent follows; there is no second assessment. A failed assessment is logged and the turn answers with what it has. It shows in the debug panel as the `assess` tool.
    - TODO (decide): allow up to 3 rounds of one step each instead of one round of 3 steps, at the cost of more model calls.
3. Answer agent
    - This agent takes all the context and data, and answers the user's query directly.