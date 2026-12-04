import re

from weekly_reports.llm import Commentary
from weekly_reports.render import director_email, manager_email, user_email
from weekly_reports.selection import manager_reports

COMMENTARY = Commentary(
    observations="Upsell revenue is up while upsell days dropped.",
    recommendations=["Target walk-ins for extensions.", "Profile customers who accept upsells."],
)


def _row(df, uid):
    return df[df["EmployeeUserId"] == uid].iloc[0]


def _director(org_df, uid=10):
    return next(t for t in manager_reports(org_df) if t.manager["EmployeeUserId"] == uid)


def _row_texts(html, name):
    """The texts of the first table row that starts with the name: the name, the station when the table has that
    column, then the figures (without their change lines)."""
    row = re.search(rf"<tr[^>]*>\s*<td[^>]*>{name}.*?</tr>", html, re.S).group(0)
    return [t.strip() for t in re.findall(r"<td[^>]*>([^<]*)", row)]


def _all_three(report_df, org_df, **kw):
    """The HTML of a user (Nikos), a manager (Maria) and a director (Eleni) email."""
    (team,) = manager_reports(report_df)
    return [
        user_email(_row(report_df, 2), COMMENTARY, "EUR", **kw)[1],
        manager_email(team, COMMENTARY, "EUR", **kw)[1],
        director_email(_director(org_df), COMMENTARY, "EUR", **kw)[1],
    ]


def test_user_email_shows_db_figures_and_commentary(report_df):
    subject, html = user_email(_row(report_df, 2), COMMENTARY, "EUR")
    assert subject == "Your Weekly Rental Performance Statistics 16/11/2026 - 22/11/2026"
    assert "Nikos" in html
    assert "16/11/2026 – 22/11/2026" in html
    assert "covers rental activity only" in html
    assert "14.120 EUR" in html
    assert ">140<" in html  # check-outs tile
    assert "-26.00%" in html
    # A red up-arrow on check-out time reads as an error unless the direction is explained.
    assert "lower is better" in html
    assert COMMENTARY.observations in html
    for rec in COMMENTARY.recommendations:
        assert rec in html
    assert "AI generated" in html


def test_commentary_is_html_escaped(report_df):
    bad = Commentary(observations="<script>x</script>", recommendations=["a & b"])
    _, html = user_email(_row(report_df, 2), bad, "EUR")
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "a &amp; b" in html


def test_manager_email_headcount_and_breakdown(report_df):
    (team,) = manager_reports(report_df)
    subject, html = manager_email(team, COMMENTARY, "EUR")
    assert subject == "Your Team's Weekly Rental Performance 16/11/2026 - 22/11/2026"
    assert "Maria" in html
    assert "16/11/2026 – 22/11/2026" in html and "covers rental activity only" in html
    assert "Your team has 2 active employees and 1 inactive employee." in html
    assert "Nikos Last2" in html and "User3 Last3" in html
    assert "User4 Last4" not in html  # no activity, not in breakdown
    assert "14.220 EUR" in html  # team upsell revenue
    assert "1 team member had no recorded activity" in html
    # Each employee's station (WorkingStation) in a column of its own after the name, empty when it's NULL (a grey
    # line under the name went unnoticed) ...
    assert ">Station</th>" in html
    assert _row_texts(html, "Nikos Last2")[:3] == ["Nikos Last2", "ATH01", "140"]
    assert _row_texts(html, "User3 Last3")[:3] == ["User3 Last3", "", "5"]
    # ... and no such column when nobody in the table has one (every aiprod row, until its next run).
    _, none = manager_email(manager_reports(report_df.assign(workingstation=None))[0], COMMENTARY, "EUR")
    assert ">Station</th>" not in none and _row_texts(none, "Nikos Last2")[:2] == ["Nikos Last2", "140"]
    # A change with nothing to compare ("–", e.g. User3's upsell days: 0 both weeks) is left out of the table.
    assert not re.search(r">\s*–</div>", html)
    assert COMMENTARY.observations in html


def test_director_email_direct_reports_then_teams(org_df):
    subject, html = director_email(_director(org_df), COMMENTARY, "EUR")
    assert subject == "Your Teams' Weekly Rental Performance 16/11/2026 - 22/11/2026"
    assert "Dear Eleni," in html
    assert "Your teams have 6 active employees and 1 inactive employee." in html
    # Totals for everyone under 10, then her own direct reports who manage nobody (11), in a section of their own.
    direct, teams = html.index("Your direct reports"), html.index("Results by team")
    assert html.index(">162<") < direct < teams  # check-outs tile
    assert _row_texts(html[direct:teams], "User11 Last11")[:2] == ["User11 Last11", "HER03"]
    assert html.count("Your direct reports") == 1
    # Their table ends with their totals, which the LLM gets as a team and may quote.
    assert _row_texts(html[direct:teams], "Total")[:3] == ["Total", "", "7"]
    # The team table has a row per team of the managers under her, busiest first. A team without activity
    # (User5's) is named under it instead of a row of zeros.
    maria = html.index("Team of Maria Last1")
    table = html[teams:maria]
    assert re.findall(r'<td align="left"[^>]*>([^<]+)', table) == ["Maria Last1"]
    assert ">Station</th>" not in table  # a team has no one station
    assert "No recorded activity this week in the team of User5 Last5." in table
    assert "· 2 teams" in html  # preheader: her direct reports aren't a team
    # Then each team with activity: Maria and her people, User4 idle.
    assert html.index("Maria Last1", maria + len("Team of Maria Last1")) < html.index("Observations")
    assert _row_texts(html[maria:], "Nikos Last2")[:2] == ["Nikos Last2", "ATH01"]
    assert "1 team member had no recorded activity" in html[maria:]
    assert "Team of User5 Last5" not in html
    assert COMMENTARY.observations in html
    # Kostas (12): his one direct report who manages nobody (13) had no activity, so that section has no table.
    _, html = director_email(_director(org_df, 12), COMMENTARY, "EUR")
    direct, teams = html.index("Your direct reports"), html.index("Results by team")
    assert "1 team member had no recorded activity" in html[direct:teams] and "<th" not in html[direct:teams]
    assert re.findall(r'<td align="left"[^>]*>([^<]+)', html[teams:])[0] == "Eleni Last10"


def test_highlights_name_best_and_worst_change(report_df):
    # User 2: every KPI -26%. Check-out time is lower-is-better, so it is the win;
    # the first other KPI (check-outs) is the one to watch.
    _, html = user_email(_row(report_df, 2), COMMENTARY, "EUR")
    assert re.search(r"Top gain.*?Avg\. check-out time.*?-26\.00%", html, re.S)
    assert re.search(r"To watch.*?Check-outs.*?-26\.00%", html, re.S)
    # The fixture has no Previous* columns, so team changes are unknown: no highlight strip.
    (team,) = manager_reports(report_df)
    _, html = manager_email(team, COMMENTARY, "EUR")
    assert "Top gain" not in html and "To watch" not in html


def test_preheader_summarises_headline_figures(report_df):
    # Inbox preview text: hidden, first in the body (before the test banner), figures from the data.
    _, u = user_email(_row(report_df, 2), COMMENTARY, "EUR", test_recipient="x <x@example.com>")
    (team,) = manager_reports(report_df)
    _, m = manager_email(team, COMMENTARY, "EUR", test_recipient="x <x@example.com>")
    for html in (u, m):
        start = html.index('id="preheader"')
        assert start < html.index("Test copy")
        assert "display:none" in html[start - 200 : start + 200]
    assert "140 check-outs · 14.120 EUR upsell revenue" in u
    assert "2 active, 1 inactive" in m


LOGO = "https://wheels-assets.s3.eu-central-1.amazonaws.com/acme/logo.png"


def test_header_is_the_tenant_logo_top_right(report_df, org_df):
    # The reference email has only the client logo, top right on white, above the greeting: no title band.
    # It is linked, and the file keeps its own pixel size, so width and height say how large to draw it
    # (Outlook desktop).
    for html in _all_three(report_df, org_df, logo_url=LOGO, logo_size=(72, 48), brand_name="ACME S.A."):
        img = re.search(r"<img [^>]*>", html).group(0)
        assert re.search(rf'<td align="right"[^>]*><img src="{re.escape(LOGO)}"', html)
        assert 'alt="ACME S.A."' in img
        assert 'width="72" height="48"' in img and "width:72px;height:48px" in img, img
        assert html.index(img) < html.index("Dear ")
    # Without a known size it is capped at 48px high.
    u, *_ = _all_three(report_df, org_df, logo_url=LOGO)
    assert re.search(rf'<img src="{re.escape(LOGO)}"[^>]* height="48" style="[^"]*height:48px;width:auto', u)


def test_footer_is_the_note_then_our_linked_logo(report_df, org_df):
    for html in _all_three(report_df, org_df):
        # Without a tenant logo the only image is our own: nothing client-specific in the templates.
        assert "hertz" not in html.lower()
        imgs = re.findall(r"<img\b[^>]*>", html, re.I)
        assert len(imgs) == 1 and 'alt="wheelsys.com"' in imgs[0], imgs
        img = imgs[0]
        assert html.index("AI generated") < html.index(img) < html.index("</body>")
        # Linked, not embedded: Gmail doesn't show data: images.
        assert 'src="https://wheels-assets.s3.eu-central-1.amazonaws.com/wheelsys.png"' in img
        assert 'width="160" height="18"' in img and "width:160px;height:18px" in img
        assert "data:image" not in html
        # One row, two cells: the note wraps in the left cell, the logo is right-aligned and
        # vertically centred in the right cell.
        row = re.search(r"<tr>((?:(?!</?tr>).)*AI generated(?:(?!</tr>).)*)</tr>", html, re.S).group(1)
        note_td, logo_td = re.findall(r"<td[^>]*>", row)
        assert row.index("AI generated") < row.index(logo_td) < row.index('alt="wheelsys.com"')
        assert 'align="right"' in logo_td and "vertical-align:middle" in logo_td
        assert "vertical-align:middle" in note_td


def test_email_keeps_its_light_look_in_dark_mode(report_df, org_df):
    # Phone mail apps in dark mode turned the white card black; the reference stays white everywhere.
    # Outlook for iPhone ignores color-scheme and recolors the email; it marks what it changed
    # with data-ogsc (text) / data-ogsb (background), which a style rule can match to restore them.
    u, m, d = _all_three(report_df, org_df)
    for html in (u, m, d):
        head = html[: html.index("</head>")]
        assert '<meta name="color-scheme" content="light only">' in head
        assert '<meta name="supported-color-schemes" content="light only">' in head
        assert "color-scheme:light only" in head.replace(": ", ":")
        assert re.search(r"\[data-ogsb\] \.lc-b-ffffff[^{]*\{background-color:#ffffff !important", head)  # white card
        assert re.search(r"\[data-ogsc\] \.lc-c-111827[^{]*\{color:#111827 !important", head)  # dark text
        body = html[html.index("<body") :]
        for tag in re.findall(r"<[a-z]+\b[^>]*>", body):
            for hex_ in re.findall(r'(?<![-\w])color:(#[0-9a-fA-F]{6})', tag):
                assert f"lc-c-{hex_[1:].lower()}" in tag, tag
            for hex_ in re.findall(r'(?:background:|bgcolor=")(#[0-9a-fA-F]{6})', tag):
                assert f"lc-b-{hex_[1:].lower()}" in tag, tag
    assert re.search(r'<table [^>]*max-width:640px[^>]*class="[^"]*lc-b-ffffff', u)  # the card itself


def test_outlook_desktop_and_phone_layout(report_df, org_df):
    u, m, d = _all_three(report_df, org_df)
    for html in (u, m, d):
        # Outlook doesn't inherit font-family into nested tables: the tiles rendered in Times New Roman.
        assert "<!--[if mso]><style>" in html  # Outlook-only font override
        for cell in re.findall(r"<t[dh]\b[^>]*>", html):
            assert "font-family" in cell, cell
    # A fixed width overflows phone screens; Outlook desktop ignores max-width, so it gets a fixed table.
    assert not re.search(r"(?<!max-)width:640px", u)
    assert "max-width:640px" in u and "<!--[if mso]>" in u
    # Outlook ignores <ul> padding, so the bullets hung outside the column: numbered table rows instead.
    assert "<ul" not in u and "<li" not in u
    for n, rec in enumerate(COMMENTARY.recommendations, 1):
        assert re.search(rf">{n}</td>.*?{re.escape(rec)}", u, re.S)
