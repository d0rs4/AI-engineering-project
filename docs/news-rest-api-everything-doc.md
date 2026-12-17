# NewsAPI: `GET /v2/everything`

Search through millions of articles from over 150,000 large and small news
sources and blogs. This endpoint suits article discovery and analysis.

```
GET https://newsapi.org/v2/everything?q=...
X-Api-Key: <your key>
```

## Request parameters

| Parameter | Type | Required | Default | Description |
|---|---|---|---|---|
| `apiKey` | string | **yes** | – | Your API key. Can also be sent in the `X-Api-Key` HTTP header (recommended: keeps the key out of URLs and logs). |
| `q` | string | no\* | – | Keywords or phrases to search for in the article title and body. Supports advanced search (see below). Must be URL-encoded. Max 500 characters. |
| `searchIn` | string | no | all fields | Restrict the `q` search to some fields: `title`, `description`, `content`, comma-separated (e.g. `title,content`). The docs say you generally should not need to set this. |
| `sources` | string | no | – | Comma-separated source identifiers (max 20). Find them with the `/sources` endpoint or the sources index. |
| `domains` | string | no | – | Comma-separated domains to restrict the search to (e.g. `bbc.co.uk,techcrunch.com,engadget.com`). |
| `excludeDomains` | string | no | – | Comma-separated domains to remove from the results. |
| `from` | ISO 8601 date/time | no | oldest allowed by plan | Oldest article allowed, e.g. `2026-12-17` or `2026-12-17T12:21:51`. |
| `to` | ISO 8601 date/time | no | newest allowed by plan | Newest article allowed, same format as `from`. |
| `language` | string | no | all languages | 2-letter ISO-639-1 code: `ar`, `de`, `en`, `es`, `fr`, `he`, `it`, `nl`, `no`, `pt`, `ru`, `sv`, `ud`, `zh`. |
| `sortBy` | string | no | `publishedAt` | `relevancy`: closest to `q` first. `popularity`: popular sources and publishers first. `publishedAt`: newest first. |
| `pageSize` | int | no | `100` | Results per page. Max `100`. |
| `page` | int | no | `1` | Page through the results. |

\* The docs mark only `apiKey` as required, but in practice a search needs at
least one of `q`, `sources` or `domains`.

### Advanced search in `q`

| Syntax | Meaning | Example |
|---|---|---|
| `"..."` | Exact phrase | `"share price"` |
| `+word` | Must appear | `+bitcoin` |
| `-word` | Must not appear | `-bitcoin` |
| `AND` / `OR` / `NOT`, `( )` | Boolean logic with grouping | `crypto AND (ethereum OR litecoin) NOT bitcoin` |

## Response

| Field | Type | Description |
|---|---|---|
| `status` | string | `ok` or `error`. On error, `code` and `message` are set instead of the fields below. |
| `totalResults` | int | Total number of matching articles. Only a limited number are returned; use `page` to page through them. |
| `articles` | array | The results (see below). |

### Article object

| Field | Type | Description |
|---|---|---|
| `source` | object | `{ "id": string \| null, "name": string }`: identifier and display name of the source. |
| `author` | string \| null | The author of the article. |
| `title` | string | The headline or title of the article. |
| `description` | string \| null | A description or snippet from the article. |
| `url` | string | The direct URL to the article. |
| `urlToImage` | string \| null | URL to a relevant image for the article. |
| `publishedAt` | string | Publish time in UTC, e.g. `2026-12-16T12:15:00Z`. |
| `content` | string \| null | Unformatted article content, where available, **truncated to 200 characters**. |

### Example

```json
{
  "status": "ok",
  "totalResults": 2692,
  "articles": [
    {
      "source": { "id": null, "name": "Example News" },
      "author": "Jane Doe",
      "title": "Example headline",
      "description": "One or two sentences describing the article…",
      "url": "https://example.com/article",
      "urlToImage": "https://example.com/image.jpg",
      "publishedAt": "2026-12-16T12:15:00Z",
      "content": "First ~200 characters of the article… [+2257 chars]"
    }
  ]
}
```

## Observed behaviour (free Developer plan, our test requests 2026-12-17)

Not in the official docs; seen in `docs/news-api-example/`.

- **Results are capped at ~100**: `totalResults` was 6,061 and 2,692, but each
  request returned 98–99 articles.
- `content` ends with a marker like `… [+2257 chars]` (the length of the rest of
  the article). Some `content` is junk: cookie banners or garbled text.
- `author` is often `null`; `source.id` is `null` for most sources.
- Aggregators show up a lot (Biztoc.com: 28 of 99 results). Google News items
  bundle several stories, with HTML in `description` and a consent-page `url`.
- Duplicate titles occur (3–6 per 100 results).
- `language=en` still let one non-English Google News item through.
- `sortBy=publishedAt` with a broad `q` fills all 100 results from a single day,
  most of them off-topic.

## Free plan limits (from https://newsapi.org/pricing and /terms)

- 100 requests per day. Every HTTP request counts, including every page.
- Articles are delayed by 24 hours, and you can search up to one month back.
- Development and testing only, not production.
