---
title: Knowledge Graph Question Answering with Ambiguous Query
type: paper
paper_id: doi:10.1145/3543507.3583316
tags:
- entity_type/paper
- topic/knowledge_graph_qa
- topic/retrieval_augmented_generation
- topic/embeddings_and_similarity
created: '2027-01-02'
last_modified: '2027-01-02'
generated:
  by: helpers/misc/paper_briefs.py/trial-1
  at: '2027-01-01T00:00:00+00:00'
sources:
- id: archive
  resource: memory/data/literature/openalex/10.1145_3543507.3583316.json
  title: harvested archive JSON
doi: 10.1145/3543507.3583316
openalex_id: W4367047153
authors:
- Lihui Liu
- Yuzhong Chen
- Mahashweta Das
- Hao Yang
- Hanghang Tong
year: 2023
venue: International World Wide Web Conference (WWW)
url: https://doi.org/10.1145/3543507.3583316
permalink: /references/papers/knowledge-graph-question-answering-with-ambiguous-query
---

# Knowledge Graph Question Answering with Ambiguous Query

Lihui Liu, Yuzhong Chen, Mahashweta Das, Hao Yang, Hanghang Tong — 2023 — International World Wide Web Conference (WWW).
DOI: 10.1145/3543507.3583316 OpenAlex: W4367047153 [link](https://doi.org/10.1145/3543507.3583316)

## Abstract

Knowledge graph question answering aims to identify answers of the query according to the facts in the knowledge graph. In the vast majority of the existing works, the input queries are considered perfect and can precisely express the user’s query intention. However, in reality, input queries might be ambiguous and elusive which only contain a limited amount of information. Directly answering these ambiguous queries may yield unwanted answers and deteriorate user experience. In this paper, we propose PReFNet which focuses on answering ambiguous queries with pseudo relevance feedback on knowledge graphs. In order to leverage the hidden (pseudo) relevance information existed in the results that are initially returned from a given query, PReFNet treats the top-k returned candidate answers as a set of most relevant answers, and uses variational Bayesian inference to infer user’s query intention. To boost the quality of the inferred queries, a neighborhood embedding based VGAE model is used to prune inferior inferred queries. The inferred high quality queries will be returned to the users to help them search with ease. Moreover, all the high-quality candidate nodes will be re-ranked according to the inferred queries. The experiment results show that our proposed method can recommend high-quality query graphs to users and improve the question answering accuracy.

## Topics

- knowledge_graph_qa
- retrieval_augmented_generation
- embeddings_and_similarity

## Graph

- paper node: `paper:doi:10.1145/3543507.3583316`
- studies edges: 3
- identifiers: doi=10.1145/3543507.3583316, openalex=W4367047153

## Discussed in

_(no conversation references)_

## Runs

_(no matching runs)_

## Sources

- archive: `memory/data/literature/openalex/10.1145_3543507.3583316.json`
- url: https://doi.org/10.1145/3543507.3583316
- harvested via: openalex
