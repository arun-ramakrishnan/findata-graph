---
title: 'FinanceBench: A New Benchmark for Financial Question Answering'
type: paper
paper_id: doi:10.48550/arxiv.2311.11944
tags:
- entity_type/paper
- topic/knowledge_graph_qa
- topic/financial_question_answering
created: '2027-01-02'
last_modified: '2027-01-02'
generated:
  by: helpers/misc/paper_briefs.py/trial-1
  at: '2027-01-01T00:00:00+00:00'
sources:
- id: archive
  resource: memory/data/literature/openalex/10.48550_arxiv.2311.11944.json
  title: harvested archive JSON
doi: 10.48550/arxiv.2311.11944
openalex_id: W4388926382
authors:
- Pranab Islam
- A. Kannappan
- Douwe Kiela
- Rebecca Qian
- Nino Scherrer
- Bertie Vidgen
year: 2023
venue: arXiv
url: http://arxiv.org/abs/2311.11944
permalink: /references/papers/financebench-a-new-benchmark-for-financial-question-answerin
---

# FinanceBench: A New Benchmark for Financial Question Answering

Pranab Islam, A. Kannappan, Douwe Kiela, Rebecca Qian, Nino Scherrer, Bertie Vidgen — 2023 — arXiv.
DOI: 10.48550/arxiv.2311.11944 OpenAlex: W4388926382 [link](http://arxiv.org/abs/2311.11944)

## Abstract

FinanceBench is a first-of-its-kind test suite for evaluating the performance of LLMs on open book financial question answering (QA). It comprises 10,231 questions about publicly traded companies, with corresponding answers and evidence strings. The questions in FinanceBench are ecologically valid and cover a diverse set of scenarios. They are intended to be clear-cut and straightforward to answer to serve as a minimum performance standard. We test 16 state of the art model configurations (including GPT-4-Turbo, Llama2 and Claude2, with vector stores and long context prompts) on a sample of 150 cases from FinanceBench, and manually review their answers (n=2,400). The cases are available open-source. We show that existing LLMs have clear limitations for financial QA. Notably, GPT-4-Turbo used with a retrieval system incorrectly answered or refused to answer 81% of questions. While augmentation techniques such as using longer context window to feed in relevant evidence improve performance, they are unrealistic for enterprise settings due to increased latency and cannot support larger financial documents. We find that all models examined exhibit weaknesses, such as hallucinations, that limit their suitability for use by enterprises.

## Topics

- knowledge_graph_qa
- financial_question_answering

## Graph

- paper node: `paper:doi:10.48550/arxiv.2311.11944`
- studies edges: 2
- identifiers: doi=10.48550/arxiv.2311.11944, openalex=W4388926382

## Discussed in

_(no conversation references)_

## Runs

_(no matching runs)_

## Sources

- archive: `memory/data/literature/openalex/10.48550_arxiv.2311.11944.json`
- url: http://arxiv.org/abs/2311.11944
- harvested via: openalex
