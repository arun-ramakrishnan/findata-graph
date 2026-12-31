---
title: 'AR-RAG: Autoregressive Retrieval Augmentation for Image Generation'
type: paper
paper_id: arxiv:2506.06962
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
  resource: memory/data/literature/arxiv/2506.06962.json
  title: harvested archive JSON
arxiv_id: '2506.06962'
authors:
- Jingyuan Qi
- Zhiyang Xu
- Qifan Wang
- Lifu Huang
year: 2025
venue: arXiv
url: http://arxiv.org/abs/2506.06962v3
permalink: /references/papers/ar-rag-autoregressive-retrieval-augmentation-for-image-gener
---

# AR-RAG: Autoregressive Retrieval Augmentation for Image Generation

Jingyuan Qi, Zhiyang Xu, Qifan Wang, Lifu Huang — 2025 — arXiv.
arXiv: 2506.06962 [link](http://arxiv.org/abs/2506.06962v3)

## Abstract

We introduce Autoregressive Retrieval Augmentation (AR-RAG), a novel paradigm that enhances image generation by autoregressively incorporating knearest neighbor retrievals at the patch level. Unlike prior methods that perform a single, static retrieval before generation and condition the entire generation on fixed reference images, AR-RAG performs context-aware retrievals at each generation step, using prior-generated patches as queries to retrieve and incorporate the most relevant patch-level visual references, enabling the model to respond to evolving generation needs while avoiding limitations (e.g., over-copying, stylistic bias, etc.) prevalent in existing methods. To realize AR-RAG, we propose two parallel frameworks: (1) Distribution-Augmentation in Decoding (DAiD), a training-free plug-and-use decoding strategy that directly merges the distribution of model-predicted patches with the distribution of retrieved patches, and (2) Feature-Augmentation in Decoding (FAiD), a parameter-efficient fine-tuning method that progressively smooths the features of retrieved patches via multi-scale convolution operations and leverages them to augment the image generation process. We validate the effectiveness of AR-RAG on widely adopted benchmarks, including Midjourney-30K, GenEval and DPG-Bench, demonstrating significant performance gains over state-of-the-art image generation models.

## Topics

- retrieval_augmented_generation

## Graph

- paper node: `paper:arxiv:2506.06962`
- studies edges: 1
- identifiers: arxiv=2506.06962

## Discussed in

_(no conversation references)_

## Runs

_(no matching runs)_

## Sources

- archive: `memory/data/literature/arxiv/2506.06962.json`
- url: http://arxiv.org/abs/2506.06962v3
- harvested via: arxiv
