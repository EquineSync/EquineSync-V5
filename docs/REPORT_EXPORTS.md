# Report exports: manifest, native Excel, and PDF (FD-2026-09-09-14)

Status: `BUILT` — founder decision, 9 Sep 2026: export formats for launch are manifest download, native Excel, and PDF for customer-facing finance, provider, horse, task, inventory, and compliance reports. CSV may remain a support/admin utility; customer-facing export claims should be Excel/PDF where reports are sold as business records. Before this, the advanced reports produced audited export manifests only (RF12). The generators are `core/report_exports.py`, the routes `routes/report_exports.py`, the tests `backend/tests/test_report_exports.py`.

## The six report families

| Family | Sources (collection) | Read capability per source |
| --- | --- | --- |
| `finance` | owner invoices (`invoices`), payments (`payments`), expenses (`expenses`), provider invoices (`provider_invoices`) | `financial:read` |
| `provider` | service providers (`service_providers`), horse assignments (`horse_provider_assignments`), service requests (`service_requests`), provider invoices | `operations:read`; provider invoices `financial:read` |
| `horse` | horses (`horses`), vaccines and Coggins (`health_reminders`), farrier history, medication logs, injury and lameness cases | `operations:read`; health sources `health:read` |
| `task` | Task Engine tasks (`tasks`), staff shifts (`staff_shifts`) | `operations:read`; shifts `staff:read` |
| `inventory` | inventory (`inventory`), equipment and tack (`equipment_items`) | `operations:read` |
| `compliance` | health documents (`health_documents`), document requests (`document_requests`), forms and signatures (`digital_forms`) | `health:read`; documents `communication:read` |

Every source is barn-scoped, skips rows carrying `archived_at`, honours the same simple equality filters the custom builder takes (`{"status": "paid"}`, `{"category": ["feed", "hay"]}`), and needs its own read capability on top of `reporting:read`. A source the caller may not read is left out and named in the `X-EquineSync-Skipped-Sources` header (and in the manifest's `skipped_sources`); a family with nothing readable is refused.

## Formats

| Format | What you get | Content type |
| --- | --- | --- |
| `xlsx` | a real Office Open XML workbook (SpreadsheetML), one worksheet per source, bold header row, column widths, numbers as numeric cells, text as inline strings. Written with the standard library; no new dependency. | `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet` |
| `pdf` | a landscape PDF (PyMuPDF, already a backend dependency): title, barn, generated-at, one section per source with a header row repeated on every page, cells truncated to their column with an ellipsis, page numbers. | `application/pdf` |
| `manifest` | the same tables as JSON (`export_manifest_ready`), the download the founder kept beside the two binary formats. | `application/json` |

Columns are the record's top-level fields plus the backlog `data.*` fields, preferred columns first; lists are joined with `; `, nested objects serialised; keys shaped like secrets (`password`, `secret`, `token`, `api_key`, `*_hash`, `private_key`) are never exported.

## Surfaces

| Route | Who | What |
| --- | --- | --- |
| `GET /reports/families` | `reporting:read` | the six families, their sources with `readable` per caller, the formats and content types |
| `POST /reports/families/{family}/export` | `reporting:read` plus each source's capability | `{"format": "xlsx" \| "pdf" \| "manifest", "filters": {...}, "name": "..."}` → the file as an attachment (`Content-Disposition`, `X-EquineSync-Row-Count`) or the manifest JSON |
| `POST /reports/export/file` | `reporting:read` plus each module's read permission | the custom builder's `module_keys` selection as a real `.xlsx` or `.pdf`, one sheet per module, the module's declared fields leading |
| `POST /reports/export` | unchanged | the custom builder's export manifest (RF12) |

Every download writes one audit entry, `report_export.generated`, with the family or module keys, the format, the filename, the row count per section, and the skipped sources. Never the rows.

## Page

`/reports` (Advanced Reports): the custom builder gains **Excel file** and **PDF file** downloads beside the existing **Excel manifest** and **PDF manifest** buttons, and a **Report families** card offers each family as Excel, PDF, or manifest.

## What this does not do

- It does not change the QuickBooks or payroll exports (CSV-compatible manifests, RF12); CSV remains a support utility.
- It does not claim a document store: files are generated on request and returned in the response, nothing is written to object storage.
- Report rows are capped at 2,000 per source per export; longer histories need a filter.
