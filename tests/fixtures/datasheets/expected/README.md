# Human-reviewed ground truth

Do not generate expected answers from the model being evaluated. Each future
case should identify document SHA-256, exact applicable ordering code, physical
PDF page (1-based, not printed page label), table/section locator, requested
fact, expected numeric value and unit/qualifier, conditions, and acceptable
quote span or manually verified source coordinates. Include unsupported facts
(expected abstention), wrong package/suffix cases, and misleading min/typ/max
rows. Keep this metadata separate from unmodified third-party PDF bytes.

The current corpus tests validate document identity, page extraction, search,
content deduplication and fail-closed applicability. They do not qualify
electrical fact extraction; add reviewed cases after the exact revisions are
pinned. The manifest's MPN field is a candidate identity, not an assertion
that every revision is applicable.
