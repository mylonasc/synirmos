# Backend Scaling Work (Epic #191)

Interactive review notebooks for testing each backend-scaling implementation slice
([Epic #191](https://github.com/mylonasc/synirmos/issues/191)) on a single machine
before merging into `priority-api-simplifications`. This directory is temporary
working material for Epic #191; once all slices (`S1`–`S5`) are closed and merged
into the integration branch, check with the user whether any reusable pieces
should be factored out or whether `backend-scaling-work/` can be deleted.

## Convention

Every slice **S1–S5** ships a self-contained, runnable notebook in
`backend-scaling-work/notebooks/` prefixed with `BEW-S<N>` (Backend Scaling Work —
Slice `N`):

| Slice | Issue | Notebook | Focus |
| --- | --- | --- | --- |
| S1 | #193 | [BEW-S1_pipeline_logging_and_stress_harness.ipynb](notebooks/BEW-S1_pipeline_logging_and_stress_harness.ipynb) | Structured `KnowledgeBase` stage logging + 4 single-machine stress workloads |
| S2 | #194 | [BEW-S2_large_capture_batching_and_throughput.ipynb](notebooks/BEW-S2_large_capture_batching_and_throughput.ipynb) | Large binary capture, page-batched Docling PDFs, multi-chunk `ingest_text`, ingest throughput |
| S3 | #195 | [BEW-S3_resumable_async_and_multipart.ipynb](notebooks/BEW-S3_resumable_async_and_multipart.ipynb) | Resumable async ingestion, durable checkpoints, concurrent reads, and streaming multipart uploads |
| S4 | #192 | [BEW-S4_incremental_sync_and_ann_crossover.ipynb](notebooks/BEW-S4_incremental_sync_and_ann_crossover.ipynb) | Incremental LanceDB sync projection optimization, ANN crossover policy, and retired generation pruning |
| S5 | #196 | [BEW-S5_subgraph_reads_and_budget_balancing.ipynb](notebooks/BEW-S5_subgraph_reads_and_budget_balancing.ipynb) | Scoped/paginated `kb.subgraph()` reads, Studio graph pagination, and high-hub retrieval budget balancing |

## Running

From the repository root:

```bash
uv run --with jupyter jupyter lab backend-scaling-work/notebooks/
```

All notebooks run offline on disposable temporary stores and stream Synirmos's
stage-contextualized pipeline logs (`kb.ingest`, `kb.pipeline`, `kb.sync_index`,
`kb.retrieve`, `kb.replace_text`, `kb.withdraw`) directly into cell output.
