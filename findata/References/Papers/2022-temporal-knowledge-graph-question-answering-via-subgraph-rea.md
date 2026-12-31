---
title: Temporal knowledge graph question answering via subgraph reasoning
type: paper
paper_id: doi:10.1016/j.knosys.2022.109134
tags:
- entity_type/paper
- topic/knowledge_graph_qa
- topic/temporal_knowledge_graphs
created: '2027-01-01'
last_modified: '2027-01-01'
generated:
  by: helpers/misc/paper_briefs.py/trial-1
  at: '2027-01-01T00:00:00+00:00'
sources:
- id: archive
  resource: memory/data/literature/openalex/10.1016_j.knosys.2022.109134.json
  title: harvested archive JSON
doi: 10.1016/j.knosys.2022.109134
openalex_id: W4281615352
authors:
- Ziyang Chen
- Xiang Hui Zhao
- Jinzhi Liao
- Xinyi Li
- Evangelos Kanoulas
year: 2022
venue: Knowledge-Based Systems
url: https://doi.org/10.1016/j.knosys.2022.109134
permalink: /references/papers/temporal-knowledge-graph-question-answering-via-subgraph-rea
---

# Temporal knowledge graph question answering via subgraph reasoning

Ziyang Chen, Xiang Hui Zhao, Jinzhi Liao, Xinyi Li, Evangelos Kanoulas — 2022 — Knowledge-Based Systems.
DOI: 10.1016/j.knosys.2022.109134 OpenAlex: W4281615352 [link](https://doi.org/10.1016/j.knosys.2022.109134)

## Abstract

Knowledge graph question answering (KGQA) has recently received a lot of attention and many innovative methods have been proposed in this area, but few have been developed for temporal KGQA. Most of the existing temporal KGQA methods focus on semantic or temporal level matching and lack the ability to reason about time constraints. In this paper we propose a subgraph-based model for answering complex questions over temporal knowledge graphs (TKG), inspired by human cognition. Our method, called SubGraph Temporal Reasoning ( SubGTR ), consists of three main modules: implicit knowledge extraction, relevant facts search, and subgraph logic reasoning. First, the question is reformulated using background knowledge stored in the temporal knowledge graph to acquire explicit time constraints. Then, the TKG is being searched to identify relevant entities and obtain an initial scoring of them. Finally the time constraints are quantified and applied using temporal logic to reach to the final answer. To evaluate our model we experiment against temporal QA benchmarks. We observe that existing benchmarks contain many pseudo-temporal questions, and we propose Complex-CronQuestions , which a filtered version of CronQuestions and which can better demonstrate the model’s inference ability for complex temporal questions. Experimental results show that SubGTR achieves state-of-the-art performance on both CronQuestions and Complex-CronQuestions . Moreover, our model shows better performance in handling the entity cold-start problem compared to existing temporal KGQA methods.

## Topics

- knowledge_graph_qa
- temporal_knowledge_graphs

## Graph

- paper node: `paper:doi:10.1016/j.knosys.2022.109134`
- studies edges: 2
- identifiers: doi=10.1016/j.knosys.2022.109134, openalex=W4281615352

## Discussed in

_(no conversation references)_

## Runs

_(no matching runs)_

## Sources

- archive: `memory/data/literature/openalex/10.1016_j.knosys.2022.109134.json`
- url: https://doi.org/10.1016/j.knosys.2022.109134
- harvested via: openalex
