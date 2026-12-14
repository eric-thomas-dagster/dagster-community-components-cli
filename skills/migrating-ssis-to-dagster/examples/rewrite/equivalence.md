# Equivalence: converter route vs rewrite route

Each side is measured against the source facts in the spec. "lost" order pairs, a schedule that differs, a text not kept (and not marked reimplemented) and a stub are where a side does not match the source.

## `ExportSales`

| Dimension | Converter | Rewrite |
|---|---|---|
| assets | 1 | 2 |
| steps mapped | 6 | 6 |
| order | 0 kept, 3 folded, 0 not compared, 0 lost | 1 kept, 2 folded, 0 not compared, 0 lost |
| schedules equal the source | True | True |
| texts kept verbatim | 3 | 4 |
| texts marked reimplemented | 0 | 0 |
| stubs left | 4 | 0 |
| retries at least the source's | True | True |

## `ValidateFiles`

| Dimension | Converter | Rewrite |
|---|---|---|
| assets | 1 | 1 |
| steps mapped | 3 | 3 |
| order | 0 kept, 1 folded, 0 not compared, 0 lost | 0 kept, 0 folded, 1 not compared, 0 lost |
| schedules equal the source | True | True |
| texts kept verbatim | 2 | 2 |
| texts marked reimplemented | 0 | 0 |
| stubs left | 4 | 0 |
| retries at least the source's | True | True |
