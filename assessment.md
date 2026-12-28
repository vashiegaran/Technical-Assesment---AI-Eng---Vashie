TECHNICAL ASSESSMENT – AI ENGINEERING
Deadline: 1 December 2025 Total Page: 5
Mode: Remote submission via GitHub repository
Objective
This assignment is designed to assess your ability to design, build, and deploy a complete agentic AI application using GraphRAG.
You will demonstrate skills in:
● Knowledge graph creation
● RAG pipeline design
● Agent workflow planning
● Prompt engineering
● Model integration (OpenAI / Anthropic / Gemini)
● Document processing & embeddings
● API design
● End-to-end application architecture
Scope of Work
You are required to build a domain-specific Agentic GraphRAG AI system based on a topic/industry chosen by you.
Examples:
● Aviation
● Cybersecurity
● Healthcare
● Retail
● Sports analytics
● Finance
● Agriculture
● Any domain of your choice
This ensures the evaluation reflects your domain understanding + technical capability.
1. Data Collection & Knowledge Base Construction
I. Choose a domain 1
Select a niche/topic you are familiar with.
II. Prepare a dataset
Collect or create minimum 20–30 documents (PDF, text, HTML, articles, reports, manuals). These may include:
● Domain articles
● Manuals
● Public datasets
● Blog posts
● Research papers
● Knowledge base documents
III. Preprocess the documents
Implement:
● Text cleaning
● Metadata extraction
● Chunking
● Embedding generation
● Deduplication (optional)
IV. Build a Knowledge Graph (GraphRAG)
Use NetworkX, Neo4j, Memgraph, ArangoDB, LlamaIndex GraphRAG, or LangGraph graph tools.
Graph must contain:
● Nodes (concepts/entities)
● Edges (relationships)
● Weights or confidence scores
● Optional community detection / clusters
2. Agentic Workflow Design
Design a multi-step autonomous agent workflow.
The agent should be capable of:
● Understanding user intent
● Searching the knowledge graph
● Retrieving relevant chunks 2
● Reasoning over multi-hop relationships
● Generating chain-of-thought (hidden)
● Producing final grounded answers
The agent pipeline must include:
1. Intent classifier (LLM-based or rules)
2. Graph-aware retrieval
3. Context selection
4. RAG summarization
5. Final synthesis / answer generation
Optional:
● Tool-calling (search, calculator, web, etc.)
● Multi-agent collaboration
● Memory
3. GraphRAG Query Engine
Build a query engine that supports:
I. Direct Question Answering
User asks:
“How does <topic> work in <chosen domain>?”
Engine performs:
● Node similarity search
● Graph walk
● Context retrieval
● Final synthesis
II. Multi-hop Reasoning
E.g.,
“How does A affect B through C?”
III. Graph Visualization
Generate and display:
● Force-directed graph
● Community clusters 3
● Edge relationships
You may use:
● pyvis
● networkx
● graphistry
● neo4j browser
IV. Streamlit UI
Add a minimal Streamlit UI that provides a simple chat interface for querying the agent, displays relevant graph visualizations (e.g., node relationships or paths), and shows retrieved source documents or chunks. This UI is optional, but it helps demonstrate the end-to-end usability of your GraphRAG system
Deliverables
1. GitHub Repository containing:
● Source code for GraphRAG processing Agent workflow code
● API layer
● Graph data files or scripts
● Docker setup
● Frontend (if implemented)
2. Documentation (README.md) that explains:
1. System architecture overview
2. Domain chosen + dataset source
3. Knowledge graph structure (diagram preferred)
4. RAG/GraphRAG design
5. Agent workflow explanation
6. API endpoints
7. Setup & run instructions
8. Sample queries + sample responses
9. Challenges faced & learnings
3. Public Repository Link 4
Submit via email.
Functional Validation
The evaluator should be able to:
1. Clone the repo
2. Run npm install
3. Run npm run dev
4. Use the app end-to-end:
○ Enter prompt
○ Receive mock AI response
○ View visualization
○ Upload files
○ See history
○ Use settings
Evaluation Criteria
Category
Weightage
Architecture & Graph Design
25%
Agent Workflow Quality
25%
GraphRAG Retrieval & Reasoning
20%
Code Quality & Documentation
15%
API Implementation
15%
Total
100%
Bonus Points
● Implement agent memory
● Multi-agent collaboration
● Graph embeddings
● Hybrid search (vector + graph + keyword)
● Graph visual UI
● Advanced graph algorithms (PageRank/community detection) 5
● Evaluation metrics for RAG answers
6