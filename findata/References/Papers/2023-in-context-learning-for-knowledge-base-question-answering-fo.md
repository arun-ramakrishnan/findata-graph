---
title: In-Context Learning for Knowledge Base Question Answering for Unmanned Systems
  based on Large Language Models
type: paper
paper_id: arxiv:2311.02956
tags:
- entity_type/paper
- topic/knowledge_graph_qa
created: '2027-01-01'
last_modified: '2027-01-01'
generated:
  by: helpers/misc/paper_briefs.py/trial-1
  at: '2027-01-01T00:00:00+00:00'
sources:
- id: archive
  resource: memory/data/literature/arxiv/2311.02956.json
  title: harvested archive JSON
doi: 10.1007/978-981-99-7224-1_26
arxiv_id: '2311.02956'
authors:
- Yunlong Chen
- Yaming Zhang
- Jianfei Yu
- Li Yang
- Rui Xia
year: 2023
venue: arXiv
url: http://arxiv.org/abs/2311.02956v1
permalink: /references/papers/in-context-learning-for-knowledge-base-question-answering-fo
---

# In-Context Learning for Knowledge Base Question Answering for Unmanned Systems based on Large Language Models

Yunlong Chen, Yaming Zhang, Jianfei Yu, Li Yang, Rui Xia — 2023 — arXiv.
DOI: 10.1007/978-981-99-7224-1_26 arXiv: 2311.02956 [link](http://arxiv.org/abs/2311.02956v1)

## Abstract

Knowledge Base Question Answering (KBQA) aims to answer factoid questions based on knowledge bases. However, generating the most appropriate knowledge base query code based on Natural Language Questions (NLQ) poses a significant challenge in KBQA. In this work, we focus on the CCKS2023 Competition of Question Answering with Knowledge Graph Inference for Unmanned Systems. Inspired by the recent success of large language models (LLMs) like ChatGPT and GPT-3 in many QA tasks, we propose a ChatGPT-based Cypher Query Language (CQL) generation framework to generate the most appropriate CQL based on the given NLQ. Our generative framework contains six parts: an auxiliary model predicting the syntax-related information of CQL based on the given NLQ, a proper noun matcher extracting proper nouns from the given NLQ, a demonstration example selector retrieving similar examples of the input sample, a prompt constructor designing the input template of ChatGPT, a ChatGPT-based generation model generating the CQL, and an ensemble model to obtain the final answers from diversified outputs. With our ChatGPT-based CQL generation framework, we achieved the second place in the CCKS 2023 Question Answering with Knowledge Graph Inference for Unmanned Systems competition, achieving an F1-score of 0.92676.

## Topics

- knowledge_graph_qa

## Graph

- paper node: `paper:arxiv:2311.02956`
- studies edges: 1
- identifiers: doi=10.1007/978-981-99-7224-1_26, arxiv=2311.02956

## Discussed in

_(no conversation references)_

## Runs

_(no matching runs)_

## Sources

- archive: `memory/data/literature/arxiv/2311.02956.json`
- url: http://arxiv.org/abs/2311.02956v1
- harvested via: arxiv
