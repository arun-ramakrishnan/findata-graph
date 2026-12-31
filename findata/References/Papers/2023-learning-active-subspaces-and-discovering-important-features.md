---
title: Learning Active Subspaces and Discovering Important Features with Gaussian
  Radial Basis Functions Neural Networks
type: paper
paper_id: arxiv:2307.05639
tags:
- entity_type/paper
- topic/embeddings_and_similarity
created: '2027-01-01'
last_modified: '2027-01-01'
generated:
  by: helpers/misc/paper_briefs.py/trial-1
  at: '2027-01-01T00:00:00+00:00'
sources:
- id: archive
  resource: memory/data/literature/arxiv/2307.05639.json
  title: harvested archive JSON
doi: 10.1016/j.neunet.2024.106335
arxiv_id: '2307.05639'
authors:
- Danny D'Agostino
- Ilija Ilievski
- Christine Annette Shoemaker
year: 2023
venue: arXiv
url: http://arxiv.org/abs/2307.05639v2
permalink: /references/papers/learning-active-subspaces-and-discovering-important-features
---

# Learning Active Subspaces and Discovering Important Features with Gaussian Radial Basis Functions Neural Networks

Danny D'Agostino, Ilija Ilievski, Christine Annette Shoemaker — 2023 — arXiv.
DOI: 10.1016/j.neunet.2024.106335 arXiv: 2307.05639 [link](http://arxiv.org/abs/2307.05639v2)

## Abstract

Providing a model that achieves a strong predictive performance and is simultaneously interpretable by humans is one of the most difficult challenges in machine learning research due to the conflicting nature of these two objectives. To address this challenge, we propose a modification of the radial basis function neural network model by equipping its Gaussian kernel with a learnable precision matrix. We show that precious information is contained in the spectrum of the precision matrix that can be extracted once the training of the model is completed. In particular, the eigenvectors explain the directions of maximum sensitivity of the model revealing the active subspace and suggesting potential applications for supervised dimensionality reduction. At the same time, the eigenvectors highlight the relationship in terms of absolute variation between the input and the latent variables, thereby allowing us to extract a ranking of the input variables based on their importance to the prediction task enhancing the model interpretability. We conducted numerical experiments for regression, classification, and feature selection tasks, comparing our model against popular machine learning models, the state-of-the-art deep learning-based embedding feature selection techniques, and a transformer model for tabular data. Our results demonstrate that the proposed model does not only yield an attractive prediction performance compared to the competitors but also provides meaningful and interpretable results that potentially could assist the decision-making process in real-world applications. A PyTorch implementation of the model is available on GitHub at the following link. https://github.com/dannyzx/Gaussian-RBFNN

## Topics

- embeddings_and_similarity

## Graph

- paper node: `paper:arxiv:2307.05639`
- studies edges: 1
- identifiers: doi=10.1016/j.neunet.2024.106335, arxiv=2307.05639

## Discussed in

_(no conversation references)_

## Runs

_(no matching runs)_

## Sources

- archive: `memory/data/literature/arxiv/2307.05639.json`
- url: http://arxiv.org/abs/2307.05639v2
- harvested via: arxiv
