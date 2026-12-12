# Independent reference answers

cases.json contains revision-pinned cases curated from the exact committed
PDF page text in offline CI. No model inference was used to generate reference
answers. These are text-based checks, not visual verification of package
drawings or full electrical qualification.

Each case identifies the source SHA-256, exact candidate identity, physical
page, excerpt anchor and bounds, question, expected value/units, supporting
text, conditions, locator and rationale. An empty value list means expected
abstention on that bounded excerpt, not a claim that the entire PDF lacks the
fact. Wrong MPN and unsupported absolute maximum cases intentionally contain
nearby tempting values.

Do not generate expected answers from the model being evaluated. Future
cases should cover visually verified pin/pad tables, package ordering codes,
temperature/voltage qualifiers, min/typ/max rows and local-only documents.
Keep reference metadata separate from original unmodified third-party PDFs.
