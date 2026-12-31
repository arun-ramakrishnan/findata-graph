---
title: Corrective Retrieval Augmented Generation
type: paper
paper_id: doi:10.18653/2026.findings-aacl.151
tags:
- entity_type/paper
- topic/retrieval_augmented_generation
created: '2027-01-01'
last_modified: '2027-01-01'
generated:
  by: helpers/misc/paper_briefs.py/trial-1
  at: '2027-01-01T00:00:00+00:00'
sources:
- id: archive
  resource: memory/data/literature/openalex/10.18653_2026.findings-aacl.151.json
  title: harvested archive JSON
doi: 10.18653/2026.findings-aacl.151
openalex_id: W4410705984
authors:
- Shi-Qi Yan
- Jia-Chen Gu
- Yun Zhu
- Zhen-Hua Ling
year: 2026
url: https://doi.org/10.18653/2026.findings-aacl.151
permalink: /references/papers/corrective-retrieval-augmented-generation
---

# Corrective Retrieval Augmented Generation

Shi-Qi Yan, Jia-Chen Gu, Yun Zhu, Zhen-Hua Ling — 2026.
DOI: 10.18653/2026.findings-aacl.151 OpenAlex: W4410705984 [link](https://doi.org/10.18653/2026.findings-aacl.151)

## Abstract

Large language models (LLMs) inevitably exhibit hallucinations since the accuracy of generated texts cannot be secured solely by the parametric knowledge they encapsulate. Although retrieval-augmented generation (RAG) is a practicable complement to LLMs, it relies heavily on the relevance of retrieved documents, raising concerns about how the model behaves if retrieval goes wrong. To this end, we propose Corrective Retrieval Augmented Generation (CRAG), an autonomous agent that dynamically corrects and refines the retrieval content. Specifically, an agent core is introduced that perceives, decides, and executes in a closed loop. It dynamically selects and orchestrates tools, including internal retrieval, web search, keyword evaluators, semantic evaluators, and LLM evaluators, to perform multi-dimensional contextual quality evaluation and knowledge supplementation, thereby constructing accurate and precise retrieval content. Furthermore, because CRAG refines and corrects retrieved context without requiring modifications to the underlying system, it naturally serves as a plug-and-play framework that can be seamlessly integrated with a wide range of RAG-based approaches. Experiments on five datasets demonstrate that CRAG outperforms previous approaches, while its autonomous decision-making capabilities improve tool-calling efficiency and retrieval context quality.

## Topics

- retrieval_augmented_generation

## Graph

- paper node: `paper:doi:10.18653/2026.findings-aacl.151`
- studies edges: 1
- identifiers: doi=10.18653/2026.findings-aacl.151, openalex=W4410705984

## Discussed in

_(no conversation references)_

## Runs

_(no matching runs)_

## Sources

- archive: `memory/data/literature/openalex/10.18653_2026.findings-aacl.151.json`
- url: https://doi.org/10.18653/2026.findings-aacl.151
- harvested via: openalex
