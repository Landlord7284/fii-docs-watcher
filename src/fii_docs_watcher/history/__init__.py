"""Pipeline B: structured filings kept as a permanent per-fund history.

Pipeline A keeps a sliding window of documents for people to read. The four
structured filings -- Rendimentos e Amortizações and the monthly, quarterly and
annual Informe Estruturado -- arrive as XML, which nobody reads, but they are
exactly the numbers that are worth following over time. This package keeps
them, permanently, and turns them into something a person can use: a one-page
PDF card in the day folder, and an evolutionary report per fund.

The boundary with Pipeline A is the specification's (§1) and is not negotiable:

- B shares only the downloader (`fnet.client`, `fnet.listing`, `fnet.download`)
  and the watch list. It never opens a file A wrote and never touches
  `manifest.sqlite`; when it needs an XML it downloads its own.
- A's purge never depends on B. B's cards live in A's day directories and age
  out with them, which costs A nothing.
- B has its own database and its own lock, so neither pipeline ever waits on
  the other.

Fundos.NET is the only source, for the backfill and for every day after it.
The CVM open-data CSVs were weighed and declined: they would only shorten the
one-time backfill, at the permanent cost of a second column mapping whose
layout drifts independently of the XML.
"""
