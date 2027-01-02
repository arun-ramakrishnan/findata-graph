---
title: Active Retrieval Augmented Generation
type: paper
paper_id: doi:10.18653/v1/2023.emnlp-main.495
tags:
- entity_type/paper
- topic/retrieval_augmented_generation
created: '2027-01-02'
last_modified: '2027-01-02'
generated:
  by: helpers/misc/paper_briefs.py/trial-1
  at: '2027-01-01T00:00:00+00:00'
sources:
- id: archive
  resource: memory/data/literature/openalex/10.18653_v1_2023.emnlp-main.495.json
  title: harvested archive JSON
doi: 10.18653/v1/2023.emnlp-main.495
openalex_id: W4389519118
authors:
- Zhengbao Jiang
- Frank F. Xu
- Luyu Gao
- Zhiqing Sun
- Qian Liu
- Jane Dwivedi-Yu
- Yiming Yang
- Jamie Callan
- Graham Neubig
year: 2023
venue: Conference on Empirical Methods in Natural Language Processing (EMNLP)
url: https://doi.org/10.18653/v1/2023.emnlp-main.495
permalink: /references/papers/active-retrieval-augmented-generation
---

# Active Retrieval Augmented Generation

Zhengbao Jiang, Frank F. Xu, Luyu Gao, Zhiqing Sun, Qian Liu, Jane Dwivedi-Yu, Yiming Yang, Jamie Callan, Graham Neubig — 2023 — Conference on Empirical Methods in Natural Language Processing (EMNLP).
DOI: 10.18653/v1/2023.emnlp-main.495 OpenAlex: W4389519118 [link](https://doi.org/10.18653/v1/2023.emnlp-main.495)

## Abstract

Despite the remarkable ability of large language models (LMs) to comprehend and generate language, they have a tendency to hallucinate and create factually inaccurate output. Augmenting LMs by retrieving information from external knowledge resources is one promising solution. Most existing retrieval augmented LMs employ a retrieve-and-generate setup that only retrieves information once based on the input. This is limiting, however, in more general scenarios involving generation of long texts, where continually gathering information throughout generation is essential. In this work, we provide a generalized view of active retrieval augmented generation, methods that actively decide when and what to retrieve across the course of the generation. We propose Forward-Looking Active REtrieval augmented generation (FLARE), a generic method which iteratively uses a prediction of the upcoming sentence to anticipate future content, which is then utilized as a query to retrieve relevant documents to regenerate the sentence if it contains low-confidence tokens. We test FLARE along with baselines comprehensively over 4 long-form knowledge-intensive generation tasks/datasets. FLARE achieves superior or competitive performance on all tasks, demonstrating the effectiveness of our method.

## Topics

- retrieval_augmented_generation

## Graph

- paper node: `paper:doi:10.18653/v1/2023.emnlp-main.495`
- studies edges: 1
- identifiers: doi=10.18653/v1/2023.emnlp-main.495, openalex=W4389519118

## Discussed in

_(no conversation references)_

## Runs

_(no matching runs)_

## Sources

- archive: `memory/data/literature/openalex/10.18653_v1_2023.emnlp-main.495.json`
- url: https://doi.org/10.18653/v1/2023.emnlp-main.495
- harvested via: openalex
