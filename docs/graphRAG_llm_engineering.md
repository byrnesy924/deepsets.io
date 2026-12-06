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