# Contributing

Use only invented SAP profile fixtures, never screenshots or customer system files. Do not share secrets, filenames, hostnames or real profile data even if you believe them redacted. Real SAP configuration/maintenance validation belongs to authorized BASIS personnel and official tooling.

Run `python3 -B -m unittest discover -s tests -v`; add a regression test for every defect and document precise supported behavior. Good contributions include synthetic examples of unsupported or ambiguous syntax, compatibility verification on another Python/OS, privacy review, and reproducible testing of static-layer comparisons.

Do not add network access, SAP execution, profile modification, guesses about formula/default/runtime semantics, automatic remediation or claims that a comparison approves a production change. Keep runtime dependencies at zero. If adding supported grammar, cite authoritative SAP documentation and add failing-then-passing synthetic tests. Disclose AI-assisted changes and personally review them.
