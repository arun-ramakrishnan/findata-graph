---
title: Enhancing Financial Question Answering with a Multi-Agent Reflection Framework
type: paper
paper_id: doi:10.1145/3677052.3698686
tags:
- entity_type/paper
- topic/knowledge_graph_qa
- topic/retrieval_augmented_generation
- topic/financial_question_answering
- topic/multi_agent_systems
created: '2027-01-02'
last_modified: '2027-01-02'
generated:
  by: helpers/misc/paper_briefs.py/trial-1
  at: '2027-01-01T00:00:00+00:00'
sources:
- id: archive
  resource: memory/data/literature/openalex/10.1145_3677052.3698686.json
  title: harvested archive JSON
doi: 10.1145/3677052.3698686
openalex_id: W4404341031
authors:
- Sorouralsadat Fatemi
- Yuheng Hu
year: 2024
venue: ACM International Conference on AI in Finance (ICAIF)
url: https://doi.org/10.1145/3677052.3698686
permalink: /references/papers/enhancing-financial-question-answering-with-a-multi-agent-re
---

# Enhancing Financial Question Answering with a Multi-Agent Reflection Framework

Sorouralsadat Fatemi, Yuheng Hu — 2024 — ACM International Conference on AI in Finance (ICAIF).
DOI: 10.1145/3677052.3698686 OpenAlex: W4404341031 [link](https://doi.org/10.1145/3677052.3698686)

## Abstract

While Large Language Models (LLMs) have shown impressive capabilities in numerous Natural Language Processing (NLP) tasks, they still struggle with financial question answering (QA), particularly when numerical reasoning is required. Recently, LLM-based multi-agent frameworks have demonstrated remarkable effectiveness in multi-step reasoning, which is crucial for financial QA tasks as it involves extracting relevant information from tables and text and then performing numerical reasoning on the extracted data to infer answers. In this study, we propose a multi-agent framework incorporating a critic agent that reflects on the reasoning steps and final answers for each question. Additionally, we enhance our system by adding multiple critic agents, each focusing on a specific aspect of the answer. Our results indicate that this framework significantly improves performance compared to single-agent reasoning, with an average performance increase of 15% for the LLaMA3-8B model and 5% for the LLaMA3-70B model. Furthermore, our framework performs on par with, and in some cases surpasses, larger single-agent LLMs such as LLaMA3.1-405B and GPT-4o-mini, though it falls slightly short compared to Claude-3.5 Sonnet. Overall, our framework presents an effective solution to enhance open-source LLMs for financial QA tasks, offering a cost-effective alternative to larger models like Claude-3.5 Sonnet.

## Topics

- knowledge_graph_qa
- retrieval_augmented_generation
- financial_question_answering
- multi_agent_systems

## Graph

- paper node: `paper:doi:10.1145/3677052.3698686`
- studies edges: 4
- identifiers: doi=10.1145/3677052.3698686, openalex=W4404341031

## Discussed in

_(no conversation references)_

## Runs

_(no matching runs)_

## Sources

- archive: `memory/data/literature/openalex/10.1145_3677052.3698686.json`
- url: https://doi.org/10.1145/3677052.3698686
- harvested via: openalex
