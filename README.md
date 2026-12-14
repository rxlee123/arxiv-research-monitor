# arXiv AI/ML Paper & GitHub Code Monitor

Find recent research in your fields and collect the links authors mention in abstracts and comments. Each run writes one row per matching arXiv ID to the default Apify dataset. Use a schedule for recurring searches and deduplicate across runs by `arxivId` or track revisions by `versionedId`.

## Example input

```json
{
  "categories": ["cs.AI", "cs.LG", "cs.CL", "cs.MA"],
  "query": "language model",
  "daysBack": 14,
  "maxItems": 20,
  "sortBy": "submittedDate",
  "onlyWithCodeLinks": true
}
```

With `{}` the defaults are the four categories above, no keyword, seven days, 50 papers, newest submissions first, and no link requirement. Supply 1–20 category codes. Primary and cross-listed categories both count. The optional `query` (or `keyword` in JSON) is a plain phrase up to 150 characters. arXiv searches titles and abstracts, then the Actor checks for a case-insensitive substring with whitespace normalized. Omit quotes and query operators.

`daysBack` (1–3650) is a rolling UTC window. `lastUpdatedDate` uses the revision timestamp. `submittedDate` and `relevance` use the original publication timestamp. Sorting follows arXiv in descending order. `maxItems` accepts 1–1000. A run scans up to 5,000 candidates, so selective searches, especially relevance sorting, may return fewer items. New papers may appear after indexing delays.

## Results

Open **Dataset** and export JSON to retain arrays. Each record includes `arxivId`, `versionedId`, `title`, `authors`, `abstract`, `comment`, `published`, `updated`, `primaryCategory`, `secondaryCategories`, `abstractUrl`, `pdfUrl`, `githubUrls`, `huggingFaceUrls`, and `projectUrls`. Missing comments and link groups produce an empty string and empty arrays respectively.

`onlyWithCodeLinks` accepts a GitHub repository-shaped URL or a Hugging Face link, including models, datasets and Spaces. Other HTTP(S) links are project candidates and can include unrelated references. Links are unverified. The Actor never opens them or downloads PDFs. No link guarantees that code is available.

## Source and limits

Uses the [official arXiv API](https://info.arxiv.org/help/api/index.html) with one connection at a time, 50 entries per page, a 3.1 second pause between pages, and up to three retries with backoff for transient failures. Avoid overlapping scheduled runs. Respect [arXiv terms](https://info.arxiv.org/help/api/tou.html) and the rights of authors when reusing metadata. Thank you to arXiv for use of its open access interoperability. This independent tool has no arXiv affiliation.

## Pay per event

Proposed Console event `paper-monitored` (Paper monitored): **$0.003 per unique arXiv paper per run**. At that rate, 20 papers would cost $0.06 in event charges. Empty results incur no event charges. The same paper can be charged again in a later run. Check the published Pricing tab for actual rates. Local runs skip billing.

## Development

Use Python 3.12. Install `pip install -r requirements.txt pytest` and run `python -m pytest -q` for offline tests. To run locally, place input JSON in `storage/key_value_stores/default/INPUT.json` and use `python main.py`. Results go to `storage/datasets/default/`. Local and non-PPE runs skip the optional `paper-monitored` event. Only a platform run configured for pay-per-event checks the event budget and charges using a run-and-paper-specific idempotency key before saving. A failed dataset write after charging can leave an incomplete result.

MIT covers the source code. Papers and linked resources retain their own licenses.

[RannyX on Apify](https://apify.com/rannyx) · [Live data monitors](https://rxlee123.github.io/#apify) · [7-in-1 Developer Suite ($49)](https://rxlee3.gumroad.com/l/memccg)
