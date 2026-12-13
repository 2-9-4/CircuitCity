# Electrical interface contracts (#12)

The v1 sidecar is a scenario-scoped, typed contract over an exact KiCad-exported
netlist digest. It is not a generated schematic or a second editable netlist.
Bind each declared port to the exported reference/pin pair; exact net membership
is checked, including unexpected attachments and stale native revisions. A
contract covers only listed nets in one operating scenario. The caller must
enumerate normal, reset, power-off and environmental/load corners, and eventually
ensure all required design interfaces are covered.

- All scalar bounds are SI `Rated` quantities with min/max qualifier, explicit
  scenario conditions, and evidence refs. Typical/nominal/measured values are
  not accepted as guaranteed limits. Unknown values stay unknown and block.
  No implicit unit conversions or condition subsumption. Use manufacturer
  limits or independently justified conservative calculations.
- Host-owned ElectricalReview binds the complete contract digest and individual
  net/bus/differential/physical claim digests, including all provenance and
  qualitative states. References alone do not prove factual correctness; only
  a trusted independent reviewer may populate the manifest. A model cannot
  self-approve. The scheduler adapter receives explicit trusted input artifact
  refs for the actual KiCad XML and review manifest and checks byte hashes.
- Power: one active source, aggregate maximum continuous/peak/inrush demand
  versus minimum guaranteed available current. Peak includes inrush and all
  load maxima are assumed coincident; peak duration sums one event per load, conservatively covering staggered
  events. Repeated peaks/recovery and duty-cycle constraints require separate review. Supply voltage envelope includes ripple/transients; ripple also
  separately limited. Ready time is source latest valid time versus earliest
  load enable, referenced to common scenario time zero. Disabled endpoints
  require reviewed safe-when-off assertion. Parallel sources and backfeed
  through other nets/internal paths need a separate topology model.
- Digital: one push-pull driver, or open-drain sinks with one effective
  reviewed pullup; receiver thresholds, physical voltage envelope vs operating
  and absolute limits, source/sink budgets, polarity, frequency and reset
  states. Open-drain pullup current capacity must account for all released
  sink leakage; rise-time bound is for the entire loaded line, not an inferred
  RC calculation. High-Z participants are modeled as receiving loads. Open-drain endpoints
  explicitly declare receive capability and separate driver/receiver limits. Reset
  phase requires declared driver and receiver states; tri-state bus
  arbitration, level shifter timing, contention over transitions and
  cross-net sequencing require separate scenarios/review.
- Analog: one source, parallel input impedance loading (exact rational
  arithmetic), operating/absolute ranges, noise and minimum bandwidth;
  optional common-mode interval. Not SPICE or frequency-dependent analysis.
- Bus: basic I2C 7-bit address uniqueness/single controller/two open-drain
  lines; SPI unique declared chip selects; UART point-to-point; CAN/RS485
  two-wire linear topology with two declared termination endpoints and
  reviewed impedance ranges. Bus declarations are not protocol simulations.
  Differential impedance, skew and layer constraints compare reviewed
  observations against requirements; cannot derive PCB geometry from netlist.
- Mechanical/thermal envelopes compare reviewed actual interval to required
  interval. No mechanical collision solver or thermal simulation.

`check_electrical(contract, native, review)` produces deterministic
blocking findings; missing evidence/review is not a pass. `port_notes`
generates plain native-note-ready text; caller can insert via existing
schematic patch workflow. `scheduler_checker(native_ref, review_ref)`
returns the existing Scheduler Checker shape for registration as
(`electrical_interfaces`, `1`), with payload schema `electrical_contract`
version 1 and validator `load_record(ElectricalContract, raw)`.
The review input must come from the trusted host after review of the exact
proposed contract, so this checker is suitable for the subsequent acceptance
task, not a first-pass agent generation task. No agent or network calls.

The v1 model does not assert full-board coverage, validate evidence against
PDF bytes, verify native hierarchical UUID projections independently, calculate
electromagnetic effects, infer termination position, or certify hardware.
Final release still needs ERC/DRC, required corner coverage, independent review
and physical validation. Do not treat a passed scoped report as hardware approval.
