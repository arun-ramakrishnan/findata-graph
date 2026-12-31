---
title: 'FinTextQA: A Dataset for Long-form Financial Question Answering'
type: paper
paper_id: doi:10.18653/v1/2024.acl-long.328
tags:
- entity_type/paper
- topic/knowledge_graph_qa
- topic/retrieval_augmented_generation
- topic/financial_question_answering
created: '2027-01-01'
last_modified: '2027-01-01'
generated:
  by: helpers/misc/paper_briefs.py/trial-1
  at: '2027-01-01T00:00:00+00:00'
sources:
- id: archive
  resource: memory/data/literature/openalex/10.18653_v1_2024.acl-long.328.json
  title: harvested archive JSON
doi: 10.18653/v1/2024.acl-long.328
openalex_id: W4402671960
authors:
- Jian Chen
- Peilin Zhou
- Yining Hua
- Loh Xin
- Kehui Chen
- Ziyuan Li
- Bing Zhu
- Junwei Liang
year: 2024
venue: Proceedings of the conference - Association for Computational Linguistics.
  Meeting
url: https://doi.org/10.18653/v1/2024.acl-long.328
permalink: /references/papers/fintextqa-a-dataset-for-long-form-financial-question-answeri
---

# FinTextQA: A Dataset for Long-form Financial Question Answering

Jian Chen, Peilin Zhou, Yining Hua, Loh Xin, Kehui Chen, Ziyuan Li, Bing Zhu, Junwei Liang — 2024 — Proceedings of the conference - Association for Computational Linguistics. Meeting.
DOI: 10.18653/v1/2024.acl-long.328 OpenAlex: W4402671960 [link](https://doi.org/10.18653/v1/2024.acl-long.328)

## Abstract

Accurate evaluation of financial question answering (QA) systems necessitates a comprehensive dataset encompassing diverse question types and contexts. However, current financial QA datasets lack scope diversity and question complexity. This work introduces FinTextQA, a novel dataset for long-form question answering (LFQA) in finance. FinTextQA comprises 1,262 high-quality, source-attributed QA pairs extracted and selected from finance textbooks and government agency websites. Moreover, we developed a Retrieval-Augmented Generation (RAG)-based LFQA system, comprising an embedder, retriever, reranker, and generator. A multi-faceted evaluation approach, including human ranking, automatic metrics, and GPT-4 scoring, was employed to benchmark the performance of different LFQA system configurations under heightened noisy conditions. The results indicate that: (1) Among all compared generators, Baichuan2-7B competes closely with GPT-3.5-turbo in accuracy score; (2) The most effective system configuration on our dataset involved setting the embedder, retriever, reranker, and generator as Ada2, Automated Merged Retrieval, Bge-Reranker-Base, and Baichuan2-7B, respectively; (3) models are less susceptible to noise after the length of contexts reaching a specific threshold. The dataset is publicly available at: https://huggingface.co/datasets/GPS-Lab/FinTextQA.

## Topics

- knowledge_graph_qa
- retrieval_augmented_generation
- financial_question_answering

## Graph

- paper node: `paper:doi:10.18653/v1/2024.acl-long.328`
- studies edges: 3
- identifiers: doi=10.18653/v1/2024.acl-long.328, openalex=W4402671960

## Discussed in

_(no conversation references)_

## Runs

_(no matching runs)_

## Sources

- archive: `memory/data/literature/openalex/10.18653_v1_2024.acl-long.328.json`
- url: https://doi.org/10.18653/v1/2024.acl-long.328
- harvested via: openalex
