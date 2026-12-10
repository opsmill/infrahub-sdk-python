# How we would like reports written

## Layout and length

- Under one page, with these sections in this order: Summary, Attacker's starting position, Affected code,
  Reproduction, Impact, Severity, Suggested fix.
- Start the title with the area, for example "Client", "infrahubctl", "Templates", "File handling" or
  "pytest plugin", followed by what an attacker can do.

## What every report should state

- The commit that was scanned.
- What the attacker controls: the Infrahub server's responses, a string template, a file that `infrahubctl` reads,
  or something else.
- The public function, class or `infrahubctl` command that reaches the faulty code, and the file paths and line
  numbers of that code.
- Whether the proof of concept was run in the image, or the finding comes only from reading the code.
- Which rule in `threat_model.md` the severity comes from.

## Style

- Plain English and short sentences.
- One root cause per report. Findings that share the same missing check go in one report that lists each place.
- Give the proof of concept as a unit test or a short Python script. Mock server responses with the `httpx_mock`
  fixture.
