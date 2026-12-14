# Equivalence: converter route vs rewrite route

Each side is measured against the source facts in the spec. "lost" order pairs, a schedule that differs, a text not kept (and not marked reimplemented) and a stub are where a side does not match the source.

## `Ingest Sales`

| Dimension | Converter | Rewrite |
|---|---|---|
| assets | 2 | 4 |
| steps mapped | 4 | 4 |
| order | 1 kept, 2 folded, 0 not compared, 0 lost | 3 kept, 0 folded, 0 not compared, 0 lost |
| schedules equal the source | True | True |
| texts kept verbatim | 8 | 8 |
| texts marked reimplemented | 0 | 0 |
| stubs left | 2 | 0 |
| retries at least the source's | True | True |

## `Score Sales`

| Dimension | Converter | Rewrite |
|---|---|---|
| assets | 1 | 2 |
| steps mapped | 2 | 2 |
| order | 0 kept, 1 folded, 0 not compared, 0 lost | 1 kept, 0 folded, 0 not compared, 0 lost |
| schedules equal the source | True | True |
| texts kept verbatim | 2 | 2 |
| texts marked reimplemented | 0 | 0 |
| stubs left | 2 | 0 |
| retries at least the source's | True | True |

## `Load Sales`

| Dimension | Converter | Rewrite |
|---|---|---|
| assets | 1 | 8 |
| steps mapped | 9 | 9 |
| order | 0 kept, 8 folded, 0 not compared, 0 lost | 7 kept, 0 folded, 1 not compared, 0 lost |
| schedules equal the source | True | True |
| texts kept verbatim | 11 | 11 |
| texts marked reimplemented | 0 | 0 |
| stubs left | 2 | 0 |
| retries at least the source's | True | True |

## `adf_First_Pipeline`

| Dimension | Converter | Rewrite |
|---|---|---|
| assets | 1 | 2 |
| steps mapped | 2 | 2 |
| order | 0 kept, 1 folded, 0 not compared, 0 lost | 1 kept, 0 folded, 0 not compared, 0 lost |
| schedules equal the source | True | True |
| texts kept verbatim | 0 | 3 |
| texts marked reimplemented | 0 | 0 |
| stubs left | 2 | 0 |
| retries at least the source's | True | True |
