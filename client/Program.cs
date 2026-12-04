// WeeklyReports: asks the weekly-reports API (the Python service in this repo) to send the weekly performance reports of one tenant.
//
// Double-click it: it asks for each value, shows a summary and waits for a yes.
// Command line:    WeeklyReports.exe --tenant 1234 --to me@example.com [--cc EMAIL] [--bcc EMAIL] --users 2 --managers 1 [--env dev|prod] [--defer "2026-12-07 09:00"] [--dry-run] [--url URL]
// The real run:    WeeklyReports.exe 1234   (prod, every report, each person's own address, the table's CC/BCC; no question asked)
using System.Globalization;
using System.Net.Http.Json;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

Console.OutputEncoding = Encoding.UTF8;

const string Usage = """
    WeeklyReports.exe --tenant ID [--to EMAIL] [--cc EMAIL] [--bcc EMAIL] [--users N] [--managers N] [--env dev|prod] [--defer "yyyy-MM-dd HH:mm"] [--dry-run] [--url URL]
    WeeklyReports.exe ID

      --tenant    tenant id (required; the number alone works too)
      --to        test: send every email to this address. Left out: each person gets their own email (prod only)
      --cc        copy every email to this address, instead of the table's CC (with --to: instead of none)
      --bcc       blind-copy every email to this address, instead of the table's BCC (with --to: instead of none)
      --users     how many user reports, 0 = all (default 0)
      --managers  how many manager reports, 0 = all (default 0)
      --env       dev = the aidev database, prod = aiprod (default: dev with --to, prod without)
      --defer     deliver the emails at this time, this PC's clock, e.g. "2026-12-07 09:00" (default: now)
      --dry-run   build the emails but send nothing
      --url       the API (default http://localhost:8420)

    WeeklyReports.exe 1234 is the real run for tenant 1234: prod, every report, each person's own address
    and the table's CC/BCC. It doesn't ask first.

    Run it with no options (or double-click it) to be asked for each value.
    """;

var interactive = args.Length == 0;
if (args.Any(a => a is "--help" or "-h" or "/?"))
{
    Console.WriteLine(Usage);
    return 0;
}

Request request;
try
{
    request = interactive ? Ask() : Parse(args);
}
catch (ArgumentException e)
{
    Console.Error.WriteLine(e.Message);
    Console.Error.WriteLine();
    Console.Error.WriteLine(Usage);
    return Done(2);
}

Console.WriteLine();
Console.WriteLine(Describe(request));
if (interactive && !AskYesNo("Go ahead?", false))
    return Done(0);

Console.WriteLine($"Calling {request.Url} ... this takes about 10 seconds per report, please wait.");
using var http = new HttpClient { Timeout = TimeSpan.FromHours(3) };
HttpResponseMessage response;
try
{
    response = await http.PostAsJsonAsync($"{request.Url.TrimEnd('/')}/reports", new
    {
        tenant_id = request.Tenant,
        env = request.Env,
        email_to = request.To,
        cc = request.Cc,
        bcc = request.Bcc,
        users = request.Users,
        managers = request.Managers,
        dry_run = request.DryRun,
        defer = request.Defer?.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture),
    });
}
catch (Exception e) when (e is HttpRequestException or TaskCanceledException)
{
    Console.Error.WriteLine($"Could not reach the API at {request.Url}: {e.Message}");
    Console.Error.WriteLine("Is the API running, and can this PC reach it?");
    return Done(1);
}

var text = await response.Content.ReadAsStringAsync();
JsonNode? body = null;
try { body = JsonNode.Parse(text); } catch (JsonException) { }

if (!response.IsSuccessStatusCode || body is null)
{
    Console.Error.WriteLine($"The API refused the request ({(int)response.StatusCode}): {ErrorText(body, text)}");
    return Done(1);
}

Console.WriteLine();
foreach (var o in body["outcomes"]!.AsArray())
    Console.WriteLine($"{Str(o?["status"]),-9} {Str(o?["kind"]),-8} {Str(o?["employee_id"]),6}  {Str(o?["name"])}  {Str(o?["detail"])}".TrimEnd());
var counts = body["counts"]!.AsObject();
var summary = string.Join(", ", counts.Where(c => c.Value!.GetValue<int>() > 0).Select(c => $"{c.Value} {c.Key}"));
Console.WriteLine(summary.Length > 0 ? summary : "nothing to do");
return Done(counts["failed"]!.GetValue<int>() > 0 ? 1 : 0);


// Keep the window open when it was double-clicked, so the result can be read.
int Done(int code)
{
    if (interactive)
    {
        Console.WriteLine();
        Console.Write("Press Enter to close.");
        Console.ReadLine();
    }
    return code;
}

static Request Ask()
{
    Console.WriteLine("Weekly performance reports");
    Console.WriteLine("Press Enter to keep the value in [brackets].");
    Console.WriteLine();
    var tenant = AskInt("Tenant id", null);
    var to = AskText("Send every email to (Enter = each person's own address)", "");
    // Dev can't run without a redirect (its procedure refuses, and its rows hold '@'), so then prod is the default.
    var env = AskChoice("Environment, dev (aidev database) or prod (aiprod)", to.Length > 0 ? "dev" : "prod", "dev", "prod");
    var copies = to.Length > 0 ? "none" : "the table's";
    var cc = AskText($"CC every email to (Enter = {copies})", "");
    var bcc = AskText($"BCC every email to (Enter = {copies})", "");
    var users = AskInt("How many user reports (0 = all)", 0);
    var managers = AskInt("How many manager reports (0 = all)", 0);
    var defer = AskTime("Deliver at, this PC's time, e.g. 2026-12-07 09:00 (Enter = now)");
    var dryRun = AskYesNo("Dry run: build the emails but send nothing?", false);
    return new Request(tenant, env, OrNull(to), users, managers, dryRun, Defer: defer, Cc: OrNull(cc), Bcc: OrNull(bcc));
}

static string? OrNull(string answer) => answer.Length > 0 ? answer : null;

static DateTimeOffset? AskTime(string question)
{
    while (true)
    {
        var answer = AskText(question, "");
        if (answer.Length == 0)
            return null;
        if (LocalTime(answer) is { } time)
            return time;
        Console.WriteLine("  Please type the date and time as yyyy-MM-dd HH:mm, e.g. 2026-12-07 09:00.");
    }
}

// A time on this PC's clock (its time zone, summer time included), or null if it isn't yyyy-MM-dd HH:mm.
static DateTimeOffset? LocalTime(string value) =>
    DateTime.TryParseExact(value.Trim(), new[] { "yyyy-MM-dd HH:mm", "yyyy-MM-ddTHH:mm" }, CultureInfo.InvariantCulture,
        DateTimeStyles.AssumeLocal, out var time)
        ? new DateTimeOffset(time)
        : null;

static string AskText(string question, string? fallback)
{
    Console.Write(fallback is { Length: > 0 } ? $"{question} [{fallback}]: " : $"{question}: ");
    var answer = (Console.ReadLine() ?? throw new ArgumentException("No input.")).Trim();
    return answer.Length > 0 ? answer : fallback ?? "";
}

static int AskInt(string question, int? fallback)
{
    while (true)
    {
        if (int.TryParse(AskText(question, fallback?.ToString()), out var n) && n >= 0)
            return n;
        Console.WriteLine("  Please type a whole number.");
    }
}

static string AskChoice(string question, string fallback, params string[] choices)
{
    while (true)
    {
        var answer = AskText(question, fallback).ToLowerInvariant();
        if (choices.Contains(answer))
            return answer;
        Console.WriteLine($"  Please type {string.Join(" or ", choices)}.");
    }
}

static bool AskYesNo(string question, bool fallback)
{
    while (true)
    {
        var answer = AskText($"{question} (y/n)", fallback ? "y" : "n").ToLowerInvariant();
        if (answer is "y" or "yes")
            return true;
        if (answer is "n" or "no")
            return false;
        Console.WriteLine("  Please type y or n.");
    }
}

static Request Parse(string[] args)
{
    var request = new Request(0);
    var i = 0;
    string Next(string name) => i < args.Length ? args[i++] : throw new ArgumentException($"{name} needs a value.");
    while (i < args.Length)
    {
        var name = args[i++];
        request = name switch
        {
            "--tenant" => request with { Tenant = Number(name, Next(name)) },
            "--to" => request with { To = Next(name) },
            "--cc" => request with { Cc = Next(name) },
            "--bcc" => request with { Bcc = Next(name) },
            "--users" => request with { Users = Number(name, Next(name)) },
            "--managers" => request with { Managers = Number(name, Next(name)) },
            "--env" => request with { Env = ParseEnv(Next(name)) },
            "--defer" => request with { Defer = ParseDefer(Next(name)) },
            "--dry-run" => request with { DryRun = true },
            "--url" => request with { Url = Next(name) },
            _ when int.TryParse(name, out var id) && id > 0 => request with { Tenant = id },  // WeeklyReports.exe 1234
            _ => throw new ArgumentException($"Unknown option: {name}"),
        };
    }
    if (request.Tenant <= 0)
        throw new ArgumentException("The tenant id is required: --tenant ID, or the number alone.");
    // Dev can't run without a redirect (its procedure refuses, and its rows hold '@'), so a run without --to is prod.
    return request with { Env = request.Env ?? (request.To is null ? "prod" : "dev") };
}

static int Number(string name, string value) =>
    int.TryParse(value, out var n) && n >= 0 ? n : throw new ArgumentException($"{name} needs a whole number, not '{value}'.");

static DateTimeOffset ParseDefer(string value) =>
    LocalTime(value) ?? throw new ArgumentException($"--defer needs this PC's time as \"yyyy-MM-dd HH:mm\", e.g. \"2026-12-07 09:00\", not '{value}'.");

static string ParseEnv(string value) =>
    value.ToLowerInvariant() is "dev" or "prod" ? value.ToLowerInvariant() : throw new ArgumentException($"--env must be dev or prod, not '{value}'.");

static string Describe(Request r)
{
    static string Count(int n, string kind) => n == 0 ? $"all {kind} reports" : $"{n} {kind} report{(n == 1 ? "" : "s")}";
    var what = r.DryRun ? "Build (dry run: nothing is sent)" : "Send";
    var to = r.To ?? "each person's own address (no redirect)";
    var copies = r.To is null ? "from the table" : "none";
    var database = r.Env == "prod" ? "aiprod" : "aidev";
    var when = r.Defer is { } at ? $", delivered at {at:yyyy-MM-dd HH:mm} (this PC's time)" : "";
    return $"{what}: {Count(r.Managers, "manager")} and {Count(r.Users, "user")} for tenant {r.Tenant} ({r.Env}, {database} database), " +
           $"to {to}, CC {r.Cc ?? copies}, BCC {r.Bcc ?? copies}{when}.";
}

// FastAPI errors: {"detail": "text"}, or {"detail": [{"loc": [..., "field"], "msg": "..."}]} for invalid input.
static string ErrorText(JsonNode? body, string raw) => body?["detail"] switch
{
    JsonArray errors => string.Join("; ", errors.Select(e => $"{Str(e?["loc"]?.AsArray().LastOrDefault())}: {Str(e?["msg"])}")),
    JsonNode detail => Str(detail),
    null => raw.Length > 0 ? raw : "no details",
};

static string Str(JsonNode? node) =>
    node is null ? "" : node.GetValueKind() == JsonValueKind.String ? node.GetValue<string>() : node.ToJsonString();

record Request(
    int Tenant,
    string? Env = null,  // set once parsed: --env, else dev with --to and prod without
    string? To = null,
    int Users = 0,
    int Managers = 0,
    bool DryRun = false,
    string Url = "http://localhost:8420",
    DateTimeOffset? Defer = null,
    string? Cc = null,
    string? Bcc = null);
