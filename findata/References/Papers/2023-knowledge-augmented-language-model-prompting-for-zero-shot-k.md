---
title: Knowledge-Augmented Language Model Prompting for Zero-Shot Knowledge Graph
  Question Answering
type: paper
paper_id: doi:10.18653/v1/2023.nlrse-1.7
tags:
- entity_type/paper
- topic/knowledge_graph_qa
- topic/retrieval_augmented_generation
created: '2027-01-01'
last_modified: '2027-01-01'
generated:
  by: helpers/misc/paper_briefs.py/trial-1
  at: '2027-01-01T00:00:00+00:00'
sources:
- id: archive
  resource: memory/data/literature/openalex/10.18653_v1_2023.nlrse-1.7.json
  title: harvested archive JSON
doi: 10.18653/v1/2023.nlrse-1.7
openalex_id: W4385572149
authors:
- Jinheon Baek
- Alham Fikri Aji
- Amir Saffari
year: 2023
url: https://doi.org/10.18653/v1/2023.nlrse-1.7
permalink: /references/papers/knowledge-augmented-language-model-prompting-for-zero-shot-k
---

# Knowledge-Augmented Language Model Prompting for Zero-Shot Knowledge Graph Question Answering

Jinheon Baek, Alham Fikri Aji, Amir Saffari — 2023.
DOI: 10.18653/v1/2023.nlrse-1.7 OpenAlex: W4385572149 [link](https://doi.org/10.18653/v1/2023.nlrse-1.7)

## Abstract

Large Language Models (LLMs) are capable of performing zero-shot closed-book question answering tasks, based on their internal knowledge stored in parameters during pre-training. However, such internalized knowledge might be insufficient and incorrect, which could lead LLMs to generate factually wrong answers. Furthermore, fine-tuning LLMs to update their knowledge is expensive. To this end, we propose to augment the knowledge directly in the input of LLMs. Specifically, we first retrieve the relevant facts to the input question from the knowledge graph based on semantic similarities between the question and its associated facts. After that, we prepend the retrieved facts to the input question in the form of the prompt, which is then forwarded to LLMs to generate the answer. Our framework, Knowledge-Augmented language model PromptING (KAPING), requires no model training, thus completely zero-shot. We validate the performance of our KAPING framework on the knowledge graph question answering task, that aims to answer the user’s question based on facts over a knowledge graph, on which ours outperforms relevant zero-shot baselines by up to 48% in average, across multiple LLMs of various sizes.

## Topics

- knowledge_graph_qa
- retrieval_augmented_generation

## Graph

- paper node: `paper:doi:10.18653/v1/2023.nlrse-1.7`
- studies edges: 2
- identifiers: doi=10.18653/v1/2023.nlrse-1.7, openalex=W4385572149

## Discussed in

_(no conversation references)_

## Runs

_(no matching runs)_

## Sources

- archive: `memory/data/literature/openalex/10.18653_v1_2023.nlrse-1.7.json`
- url: https://doi.org/10.18653/v1/2023.nlrse-1.7
- harvested via: openalex
