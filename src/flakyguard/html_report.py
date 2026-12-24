"""Render flaky test results as an offline HTML document."""

from html import escape


def render_report(rows: list[dict], report_count: int) -> str:
    """Render matching flaky tests in their existing descending-score order."""
    if not rows:
        results = "<p>No flaky tests found.</p>"
    else:
        show_retries = any(row.get("retries", 0) > 0 for row in rows)
        headers = ("Test", "Flake score", "Pass", "Fail", "Skip", "Runs", "Avg time")
        if show_retries:
            headers = ("Test", "Flake score", "Pass", "Fail", "Retries", "Skip", "Runs", "Avg time")
        cells = [
            "  <tr>"
            f"<th scope=\"row\">{escape(row['name'])}{' (new)' if row.get('new') else ''}</th>"
            f"<td>{row['flake_score']}</td>"
            f"<td>{row['passes']}</td><td>{row['fails']}</td>"
            + (f"<td>{row.get('retries', 0)}</td>" if show_retries else "")
            + f"<td>{row['skips']}</td><td>{row['runs']}</td>"
            f"<td>{row['avg_duration']:.2f}s</td>"
            "</tr>"
            for row in rows
        ]
        results = "\n".join([
            "<table>",
            "<caption>Matching flaky tests, highest score first</caption>",
            "<thead><tr>",
            *[
                f'<th scope="col">{label}</th>'
                for label in headers
            ],
            "</tr></thead>",
            "<tbody>",
            *cells,
            "</tbody>",
            "</table>",
        ])
    return "\n".join([
        "<!doctype html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>FlakyGuard report</title>",
        "<style>",
        "body { max-width: 65rem; margin: auto; padding: 1rem; font: 1rem/1.5 system-ui, sans-serif; }",
        "table { border-collapse: collapse; width: 100%; }",
        "caption, th { text-align: left; }",
        "th, td { border-bottom: 1px solid #999; padding: .35rem; overflow-wrap: anywhere; }",
        "</style>",
        "</head>",
        "<body>",
        "<main>",
        "<h1>FlakyGuard report</h1>",
        f"<p>{len(rows)} flaky test(s) across {report_count} report(s).</p>",
        results,
        "</main>",
        "</body>",
        "</html>",
        "",
    ])
