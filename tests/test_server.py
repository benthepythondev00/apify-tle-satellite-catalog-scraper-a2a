import http.server
import json
import pathlib
import sys
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import generate_card  # noqa: E402
import server  # noqa: E402

FIXTURE_ROWS = [
    {
        "name": "ISS [Segment 60]",
        "date": "2026-12-29T06:04:00+00:00",
        "id": "https://tle.ivanstanojevic.me/api/tle/25544",
        "type": "Tle",
        "line1": "1 25544C 98067A   26363.25277778 -.00035701  00000+0 -62195-3 0   607",
        "line2": "2 25544  51.6324  54.5874 0006746 179.7591 204.3932 15.50086309    19",
        "satelliteid": 25544,
        "source": "TLE API",
        "scraped_at": "2026-12-16T12:00:00+00:00",
    },
    {
        "name": "ISS (NAUKA)",
        "date": "2026-12-15T20:06:22+00:00",
        "id": "https://tle.ivanstanojevic.me/api/tle/49044",
        "type": "Tle",
        "line1": "1 49044U 21066A   26349.83775562  .00005063  00000+0  96994-4 0  9997",
        "line2": "2 49044  51.6313 121.0569 0007070 132.6454 227.5131 15.49886674587363",
        "satelliteid": 49044,
        "source": "TLE API",
        "scraped_at": "2026-12-16T12:00:00+00:00",
    },
    {
        "name": "SWISSCUBE",
        "date": "2026-12-15T17:31:31+00:00",
        "id": "https://tle.ivanstanojevic.me/api/tle/35932",
        "type": "Tle",
        "line1": "1 35932U 09051B   26349.73022208  .00000676  00000+0  14231-3 0  9997",
        "line2": "2 35932  98.3983 260.7002 0007207  17.3099 342.8346 14.62780494915691",
        "satelliteid": 35932,
        "source": "TLE API",
        "scraped_at": "2026-12-16T12:00:00+00:00",
    },
]


class MockApify(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address):
        super().__init__(address, MockApifyHandler)
        self.lock = threading.Lock()
        self.actor_inputs = []
        self.runs = {}
        self.aborts = []
        self.counter = 0
        self.token = "test-token"


class MockApifyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _send(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        return query.get("token", [""])[0] == self.server.token

    def do_POST(self):
        if not self._authorized():
            return self._send(401, {"error": {"type": "unauthorized"}})
        path = urllib.parse.urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        max_results = body.get("maxResults")
        if path == "/v2/acts/benthepythondev~tle-satellite-catalog-scraper/runs":
            with self.server.lock:
                self.server.counter += 1
                run_id = f"run-{self.server.counter}"
                dataset_id = f"ds-{self.server.counter}"
                status = "FAILED" if max_results == 999 else "RUNNING"
                run = {
                    "id": run_id,
                    "status": status,
                    "defaultDatasetId": dataset_id,
                    "statusMessage": "Simulated actor failure" if status == "FAILED" else "",
                    "slow": max_results == 998,
                }
                self.server.runs[run_id] = run
                self.server.actor_inputs.append(body)
            return self._send(200, {"data": run})
        if path.startswith("/v2/actor-runs/") and path.endswith("/abort"):
            run_id = path.split("/")[3]
            with self.server.lock:
                run = self.server.runs.get(run_id)
                if run:
                    run["status"] = "ABORTED"
                self.server.aborts.append(run_id)
            return self._send(200, {"data": run or {}})
        return self._send(404, {"error": {"type": "record-not-found"}})

    def do_GET(self):
        if not self._authorized():
            return self._send(401, {"error": {"type": "unauthorized"}})
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/v2/actor-runs/"):
            run_id = path.split("/")[3]
            with self.server.lock:
                run = self.server.runs.get(run_id)
                if not run:
                    return self._send(404, {"error": {"type": "record-not-found"}})
                if run["status"] == "RUNNING" and not run.get("slow"):
                    run["status"] = "SUCCEEDED"
                payload = dict(run)
            return self._send(200, {"data": payload})
        if path.startswith("/v2/datasets/") and path.endswith("/items"):
            return self._send(200, FIXTURE_ROWS)
        return self._send(404, {"error": {"type": "record-not-found"}})


def request(url, method="GET", payload=None, headers=None, raw=None):
    data = None
    request_headers = {"X-IE-Probe": "1"}
    if raw is not None:
        data = raw.encode("utf-8") if isinstance(raw, str) else raw
        request_headers["Content-Type"] = "application/json"
    elif payload is not None:
        data = json.dumps(payload).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    if headers:
        request_headers.update(headers)
    req = urllib.request.Request(url, data=data, method=method, headers=request_headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


class A2AServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockApify(("127.0.0.1", 0))
        cls.mock_url = f"http://127.0.0.1:{cls.mock.server_address[1]}"
        cls.mock_thread = threading.Thread(target=cls.mock.serve_forever, daemon=True)
        cls.mock_thread.start()
        client = server.ApifyClient(
            token="test-token",
            base_url=cls.mock_url,
            actor="benthepythondev~tle-satellite-catalog-scraper",
            timeout=5,
            poll_interval=0.01,
        )
        cls.httpd = server.create_server(
            "127.0.0.1", 0, client=client, public_url="", bearer_token=""
        )
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.mock.shutdown()
        cls.mock.server_close()

    def rpc(self, method, params=None, headers=None, request_id=1):
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            payload["params"] = params
        status, resp_headers, body = request(self.base + "/a2a", "POST", payload, headers)
        self.assertEqual(status, 200)
        return json.loads(body.decode("utf-8"))

    def message(self, data=None, text=None, context_id=None, task_id=None):
        parts = []
        if data is not None:
            parts.append({"data": data, "mediaType": "application/json"})
        if text is not None:
            parts.append({"text": text, "mediaType": "text/plain"})
        message = {"messageId": "msg-" + str(time.time_ns()), "role": "ROLE_USER", "parts": parts}
        if context_id:
            message["contextId"] = context_id
        if task_id:
            message["taskId"] = task_id
        return message

    def last_actor_input(self):
        with self.mock.lock:
            return self.mock.actor_inputs[-1]

    # ---- discovery files -------------------------------------------------------------------------------------------

    def test_card_is_valid_a2a_v1(self):
        status, headers, body = request(self.base + "/.well-known/agent-card.json")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")
        self.assertIn("max-age=3600", headers.get("Cache-Control", ""))
        self.assertTrue(headers.get("ETag"))
        card = json.loads(body)
        committed = json.loads((ROOT / "agent-card.json").read_text(encoding="utf-8"))
        self.assertEqual(generate_card.validate_card(committed), [])
        self.assertEqual(card["supportedInterfaces"][0]["url"], self.base + "/a2a")
        self.assertEqual(card["skills"], committed["skills"])
        self.assertEqual(card["provider"], committed["provider"])
        self.assertEqual(card["capabilities"], committed["capabilities"])
        self.assertEqual(card["documentationUrl"], "https://apify.com/benthepythondev/tle-satellite-catalog-scraper")
        self.assertEqual(card["provider"], {"organization": "benthepythondev", "url": "https://apify.com/benthepythondev"})
        self.assertEqual(len(card["skills"]), 2)
        self.assertEqual(
            {s["id"] for s in card["skills"]},
            {"tle.catalog", "tle.catalog_summary"},
        )
        etag = headers["ETag"]
        status2, headers2, body2 = request(
            self.base + "/.well-known/agent-card.json", headers={"If-None-Match": etag}
        )
        self.assertEqual(status2, 304)
        self.assertEqual(body2, b"")

    def test_card_uses_configured_public_url(self):
        card = self.httpd.a2a.card_for("https://agent.example.org")
        self.assertEqual(card["supportedInterfaces"][0]["url"], "https://agent.example.org/a2a")
        catalog = self.httpd.a2a.agents_for("https://agent.example.org")
        self.assertEqual(catalog[0]["url"], "https://agent.example.org/a2a")
        self.assertEqual(catalog[0]["agent_card_url"], "https://agent.example.org/.well-known/agent-card.json")

    def test_agents_catalog_is_valid_array(self):
        status, _, body = request(self.base + "/.well-known/agents.json")
        self.assertEqual(status, 200)
        catalog = json.loads(body)
        self.assertIsInstance(catalog, list)
        self.assertEqual(len(catalog), 1)
        agent = catalog[0]
        for key in ("name", "description", "url", "version", "capabilities", "authentication"):
            self.assertIn(key, agent)
        self.assertEqual(agent["url"], self.base + "/a2a")
        self.assertEqual([c["name"] for c in agent["capabilities"]], ["catalog", "catalog_summary"])
        for cap in agent["capabilities"]:
            self.assertEqual(cap["input_schema"]["type"], "object")
            props = cap["input_schema"]["properties"]
            self.assertEqual(list(props.keys()), ["query", "maxResults"])
            self.assertEqual(props["query"]["type"], "string")
            self.assertEqual(props["query"]["minLength"], generate_card.MIN_QUERY_LENGTH)
            self.assertEqual(props["query"]["maxLength"], generate_card.MAX_QUERY_LENGTH)
            self.assertEqual(props["query"]["default"], generate_card.DEFAULT_QUERY)
            self.assertEqual(props["maxResults"]["type"], "integer")
            self.assertEqual(props["maxResults"]["minimum"], generate_card.MIN_RESULTS)
            self.assertEqual(props["maxResults"]["maximum"], generate_card.MAX_RESULTS)
            self.assertEqual(props["maxResults"]["default"], generate_card.DEFAULT_MAX_RESULTS)
            self.assertEqual(cap["input_schema"]["required"], [])
            self.assertFalse(cap["input_schema"]["additionalProperties"])

    def test_health_index_aliases_and_404(self):
        status, _, body = request(self.base + "/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "healthy")
        status, _, body = request(self.base + "/")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["product_url"], "https://apify.com/benthepythondev/tle-satellite-catalog-scraper")
        status, _, _ = request(self.base + "/agent-card.json")
        self.assertEqual(status, 200)
        status, _, _ = request(self.base + "/agents.json")
        self.assertEqual(status, 200)
        status, _, _ = request(self.base + "/does-not-exist")
        self.assertEqual(status, 404)
        status, _, _ = request(self.base + "/a2a")
        self.assertEqual(status, 405)
        status, _, _ = request(self.base + "/", "OPTIONS")
        self.assertEqual(status, 204)

    def test_committed_files_match_snapshot(self):
        snapshot = json.loads(
            (ROOT / "data" / "tle-satellite-catalog-scraper-actor.json").read_text(encoding="utf-8")
        )
        card = json.loads((ROOT / "agent-card.json").read_text(encoding="utf-8"))
        agents = json.loads((ROOT / "agents.json").read_text(encoding="utf-8"))
        base = card["supportedInterfaces"][0]["url"][: -len("/a2a")]
        self.assertEqual(card, generate_card.build_card(snapshot, base))
        self.assertEqual(agents, generate_card.build_agents(snapshot, base))
        self.assertEqual(card["name"], snapshot["title"])
        self.assertEqual(card["description"], snapshot["description"])
        self.assertEqual(card["version"], snapshot["version"])
        self.assertEqual(card["iconUrl"], snapshot["picture_url"])
        self.assertEqual(snapshot["actor"], "benthepythondev/tle-satellite-catalog-scraper")
        self.assertEqual(snapshot["store_url"], "https://apify.com/benthepythondev/tle-satellite-catalog-scraper")
        self.assertEqual(snapshot["example_input"], {"query": "ISS", "maxResults": 3})
        self.assertEqual(snapshot["pricing"]["model"], "PAY_PER_EVENT")
        self.assertEqual(
            [e["key"] for e in snapshot["pricing"]["events"]],
            ["apify-actor-start", "apify-default-dataset-item"],
        )
        prices = {e["key"]: e["price_usd_free"] for e in snapshot["pricing"]["events"]}
        self.assertEqual(prices, {"apify-actor-start": 5e-05, "apify-default-dataset-item": 0.0025})

    def test_prose_and_catalog_policy(self):
        snapshot = json.loads(
            (ROOT / "data" / "tle-satellite-catalog-scraper-actor.json").read_text(encoding="utf-8")
        )
        for name in ("README.md", "llms.txt"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("\u2014", text, name)
            self.assertNotIn("\u2013", text, name)
            self.assertNotIn("github.io", text, name)
        for name in ("agent-card.json", "agents.json"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("github.io", text, name)
            self.assertNotIn("\u2013", text, name)
            self.assertNotIn("\u2014", text.replace(snapshot["title"], ""), name)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("https://apify.com/benthepythondev/tle-satellite-catalog-scraper", readme)
        policy_files = ("README.md", "llms.txt", "agent-card.json", "agents.json")
        for name in policy_files:
            lowered = (ROOT / name).read_text(encoding="utf-8").lower()
            for forbidden in (
                "gumroad.com",
                "rapidapi.com",
                "api.market",
                "mcpize",
                "zyla",
                "apilayer",
                "apihub",
                "listingrail",
                "whop.com",
                "stripe.com",
                "paddle.com",
                "lemonsqueezy",
                "paypal",
            ):
                self.assertNotIn(forbidden, lowered, f"{forbidden} in {name}")

    # ---- JSON-RPC core ---------------------------------------------------------------------------------------------

    def test_send_message_catalog_completed(self):
        response = self.rpc(
            "SendMessage",
            {"message": self.message(data={"query": "ISS", "maxResults": 5})},
        )
        self.assertNotIn("error", response)
        task = response["result"]["task"]
        self.assertEqual(task["status"]["state"], "TASK_STATE_COMPLETED")
        self.assertEqual(len(task["artifacts"]), 1)
        artifact = task["artifacts"][0]
        payload = artifact["parts"][0]["data"]
        self.assertEqual(payload["skill"], "tle.catalog")
        self.assertEqual(payload["count"], len(FIXTURE_ROWS))
        self.assertEqual(payload["items"], FIXTURE_ROWS)
        self.assertEqual(payload["source"], "https://apify.com/benthepythondev/tle-satellite-catalog-scraper")
        self.assertEqual(payload["input"], {"query": "ISS", "maxResults": 5})
        self.assertIn("https://apify.com/benthepythondev/tle-satellite-catalog-scraper", artifact["parts"][1]["text"])
        self.assertEqual([m["role"] for m in task["history"]], ["ROLE_USER", "ROLE_AGENT"])
        self.assertEqual(task["status"]["message"]["role"], "ROLE_AGENT")
        self.assertEqual(self.last_actor_input(), {"query": "ISS", "maxResults": 5})

    def test_send_message_text_intent(self):
        response = self.rpc(
            "SendMessage",
            {"message": self.message(text="Find TLE data for Hubble")},
        )
        self.assertNotIn("error", response)
        task = response["result"]["task"]
        self.assertEqual(task["status"]["state"], "TASK_STATE_COMPLETED")
        payload = task["artifacts"][0]["parts"][0]["data"]
        self.assertEqual(payload["skill"], "tle.catalog")
        self.assertEqual(self.last_actor_input(), {"query": "Hubble", "maxResults": 3})

        response = self.rpc(
            "SendMessage",
            {"message": self.message(text="Show the top 10 TLE records for ISS")},
        )
        self.assertNotIn("error", response)
        payload = response["result"]["task"]["artifacts"][0]["parts"][0]["data"]
        self.assertEqual(payload["skill"], "tle.catalog")
        self.assertEqual(
            self.last_actor_input(), {"query": "ISS", "maxResults": 10}
        )

        response = self.rpc(
            "SendMessage",
            {"message": self.message(text='{"query": "Starlink", "maxResults": 7}')},
        )
        self.assertNotIn("error", response)
        self.assertEqual(self.last_actor_input(), {"query": "Starlink", "maxResults": 7})

    def test_send_message_default_input(self):
        response = self.rpc("SendMessage", {"message": self.message(data={})})
        self.assertNotIn("error", response)
        task = response["result"]["task"]
        self.assertEqual(task["status"]["state"], "TASK_STATE_COMPLETED")
        payload = task["artifacts"][0]["parts"][0]["data"]
        self.assertEqual(payload["skill"], "tle.catalog")
        self.assertEqual(
            self.last_actor_input(), {"query": "ISS", "maxResults": 3}
        )

        response = self.rpc("SendMessage", {"message": self.message(text="Show me TLE records")})
        self.assertNotIn("error", response)
        self.assertEqual(
            self.last_actor_input(), {"query": "ISS", "maxResults": 3}
        )

    def test_send_message_summary_skill(self):
        response = self.rpc(
            "SendMessage",
            {
                "message": self.message(
                    data={
                        "skill": "tle.catalog_summary",
                        "query": "ISS",
                        "maxResults": 10,
                    }
                )
            },
        )
        self.assertNotIn("error", response)
        task = response["result"]["task"]
        self.assertEqual(task["status"]["state"], "TASK_STATE_COMPLETED")
        payload = task["artifacts"][0]["parts"][0]["data"]
        summary = payload["summary"]
        self.assertEqual(summary["result_count"], 3)
        self.assertEqual(
            summary["dates"],
            {
                "count": 3,
                "earliest": "2026-12-15T17:31:31+00:00",
                "latest": "2026-12-29T06:04:00+00:00",
            },
        )
        self.assertEqual(
            summary["satellite_ids"],
            {"count": 3, "unique": 3, "min": 25544, "max": 49044},
        )
        self.assertEqual(
            summary["name_lengths"],
            {"count": 3, "min": 9.0, "max": 16.0, "mean": 12.0, "median": 11.0},
        )
        self.assertEqual(
            summary["line1_lengths"],
            {"count": 3, "min": 69.0, "max": 69.0, "mean": 69.0, "median": 69.0},
        )
        self.assertEqual(
            summary["line2_lengths"],
            {"count": 3, "min": 69.0, "max": 69.0, "mean": 69.0, "median": 69.0},
        )
        self.assertEqual(
            summary["record_types"],
            [{"type": "tle", "results": 3, "share": 1.0}],
        )
        self.assertEqual(
            summary["tle_checksum"],
            {
                "rows_checked": 3,
                "rows_valid": 3,
                "rows_invalid": 0,
                "line1_valid": 3,
                "line1_invalid": 0,
                "line2_valid": 3,
                "line2_invalid": 0,
            },
        )
        self.assertEqual(summary["missing_fields"], {})
        self.assertEqual(summary["first_result"]["name"], "ISS [Segment 60]")
        self.assertEqual(summary["first_result"]["satelliteid"], 25544)
        text = task["artifacts"][0]["parts"][1]["text"]
        self.assertIn("Dates", text)
        self.assertIn("Satellite ids", text)
        self.assertIn("TLE checksums", text)
        self.assertIn("Record types", text)
        self.assertIn("https://apify.com/benthepythondev/tle-satellite-catalog-scraper", text)

    def test_send_message_summary_from_text(self):
        response = self.rpc(
            "SendMessage",
            {"message": self.message(text="Summarize the TLE data for ISS")},
        )
        self.assertNotIn("error", response)
        task = response["result"]["task"]
        self.assertEqual(task["status"]["state"], "TASK_STATE_COMPLETED")
        payload = task["artifacts"][0]["parts"][0]["data"]
        self.assertEqual(payload["skill"], "tle.catalog_summary")
        self.assertEqual(self.last_actor_input(), {"query": "ISS", "maxResults": 3})

        response = self.rpc(
            "SendMessage",
            {"message": self.message(text="Check the TLE checksums for Starlink")},
        )
        self.assertNotIn("error", response)
        payload = response["result"]["task"]["artifacts"][0]["parts"][0]["data"]
        self.assertEqual(payload["skill"], "tle.catalog_summary")
        self.assertEqual(
            self.last_actor_input(), {"query": "Starlink", "maxResults": 3}
        )

        response = self.rpc(
            "SendMessage",
            {"message": self.message(text="What is the date range for TLE records matching ISS?")},
        )
        self.assertNotIn("error", response)
        payload = response["result"]["task"]["artifacts"][0]["parts"][0]["data"]
        self.assertEqual(payload["skill"], "tle.catalog_summary")
        self.assertEqual(
            self.last_actor_input(), {"query": "ISS", "maxResults": 3}
        )

    def test_accepts_wrapped_input_and_arguments(self):
        response = self.rpc(
            "SendMessage",
            {
                "message": self.message(
                    data={"skill": "tle.catalog", "input": {"query": "Starlink", "maxResults": 7}}
                )
            },
        )
        self.assertNotIn("error", response)
        self.assertEqual(self.last_actor_input(), {"query": "Starlink", "maxResults": 7})
        response = self.rpc(
            "SendMessage",
            {"message": self.message(data={"arguments": {"query": "Hurricane", "maxResults": "25"}})},
        )
        self.assertNotIn("error", response)
        self.assertEqual(self.last_actor_input(), {"query": "Hurricane", "maxResults": 25})

    def test_invalid_params_errors(self):
        cases = [
            {"maxResults": 0},
            {"maxResults": -1},
            {"maxResults": 1001},
            {"maxResults": True},
            {"maxResults": 3.5},
            {"maxResults": "abc"},
            {"maxResults": 3, "unknown": 1},
            {"maxResults": 3, "skill": "tle.nope"},
            {"query": ""},
            {"query": "   "},
            {"query": "a" * 301},
            {"query": 123},
            {"query": True},
            {"query": ["ISS"]},
        ]
        for data in cases:
            response = self.rpc("SendMessage", {"message": self.message(data=data)})
            self.assertEqual(response["error"]["code"], -32602, data)
            self.assertEqual(response["error"]["data"][0]["reason"], "INVALID_PARAMS")

    def test_invalid_message_shapes(self):
        response = self.rpc("SendMessage", {})
        self.assertEqual(response["error"]["code"], -32602)
        response = self.rpc("SendMessage", {"message": {"messageId": "m1", "role": "ROLE_AGENT", "parts": [{"text": "hi"}]}})
        self.assertEqual(response["error"]["code"], -32602)
        response = self.rpc("SendMessage", {"message": {"messageId": "m2", "role": "ROLE_USER", "parts": []}})
        self.assertEqual(response["error"]["code"], -32602)

    def test_task_lifecycle_and_listing(self):
        context_id = "ctx-lifecycle-1"
        sent = self.rpc(
            "SendMessage",
            {"message": self.message(data={"query": "ISS", "maxResults": 3}, context_id=context_id)},
        )
        task = sent["result"]["task"]
        task_id = task["id"]
        got = self.rpc("GetTask", {"id": task_id})
        self.assertEqual(got["result"]["id"], task_id)
        self.assertEqual(got["result"]["contextId"], context_id)
        self.assertEqual(got["result"]["status"]["state"], "TASK_STATE_COMPLETED")
        listed = self.rpc("ListTasks", {"contextId": context_id, "pageSize": 10, "includeArtifacts": False})
        result = listed["result"]
        self.assertEqual(result["totalSize"], 1)
        self.assertEqual(result["tasks"][0]["id"], task_id)
        self.assertNotIn("artifacts", result["tasks"][0])
        filtered = self.rpc("ListTasks", {"contextId": context_id, "status": "TASK_STATE_COMPLETED"})
        self.assertEqual(filtered["result"]["totalSize"], 1)
        filtered = self.rpc("ListTasks", {"contextId": context_id, "status": "TASK_STATE_FAILED"})
        self.assertEqual(filtered["result"]["totalSize"], 0)

    def test_get_and_cancel_unknown_and_terminal(self):
        missing = self.rpc("GetTask", {"id": "nope"})
        self.assertEqual(missing["error"]["code"], -32001)
        self.assertEqual(missing["error"]["data"][0]["reason"], "TASK_NOT_FOUND")
        cancel_missing = self.rpc("CancelTask", {"id": "nope"})
        self.assertEqual(cancel_missing["error"]["code"], -32001)
        sent = self.rpc("SendMessage", {"message": self.message(data={"query": "ISS"})})
        task_id = sent["result"]["task"]["id"]
        cancel_done = self.rpc("CancelTask", {"id": task_id})
        self.assertEqual(cancel_done["error"]["code"], -32002)
        self.assertEqual(cancel_done["error"]["data"][0]["reason"], "TASK_NOT_CANCELABLE")

    def test_unknown_method_and_unsupported_capabilities(self):
        response = self.rpc("NopeMethod", {})
        self.assertEqual(response["error"]["code"], -32601)
        for method in ("SendStreamingMessage", "SubscribeToTask", "GetExtendedAgentCard"):
            response = self.rpc(method, {})
            self.assertEqual(response["error"]["code"], -32004, method)
            self.assertEqual(response["error"]["data"][0]["reason"], "UNSUPPORTED_OPERATION")
        response = self.rpc("CreateTaskPushNotificationConfig", {})
        self.assertEqual(response["error"]["code"], -32003)

    def test_version_header(self):
        response = self.rpc("ListTasks", {}, headers={"A2A-Version": "0.3"})
        self.assertEqual(response["error"]["code"], -32009)
        response = self.rpc("ListTasks", {}, headers={"A2A-Version": "1.0"})
        self.assertNotIn("error", response)

    def test_return_immediately_and_cancel(self):
        response = self.rpc(
            "SendMessage",
            {
                "message": self.message(data={"query": "ISS", "maxResults": 998}),
                "configuration": {"returnImmediately": True},
            },
        )
        task = response["result"]["task"]
        task_id = task["id"]
        self.assertIn(task["status"]["state"], ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING"))
        deadline = time.time() + 3
        while time.time() < deadline:
            with self.mock.lock:
                if self.mock.actor_inputs and self.mock.actor_inputs[-1].get("maxResults") == 998:
                    break
            time.sleep(0.01)
        canceled = self.rpc("CancelTask", {"id": task_id})
        self.assertEqual(canceled["result"]["status"]["state"], "TASK_STATE_CANCELED")
        deadline = time.time() + 3
        while time.time() < deadline and not self.mock.aborts:
            time.sleep(0.01)
        self.assertTrue(self.mock.aborts)
        got = self.rpc("GetTask", {"id": task_id})
        self.assertEqual(got["result"]["status"]["state"], "TASK_STATE_CANCELED")

    def test_return_immediately_completes(self):
        response = self.rpc(
            "SendMessage",
            {
                "message": self.message(data={"query": "ISS", "maxResults": 4}),
                "configuration": {"returnImmediately": True},
            },
        )
        task_id = response["result"]["task"]["id"]
        deadline = time.time() + 3
        state = None
        while time.time() < deadline:
            got = self.rpc("GetTask", {"id": task_id})
            state = got["result"]["status"]["state"]
            if state in ("TASK_STATE_COMPLETED", "TASK_STATE_FAILED"):
                break
            time.sleep(0.02)
        self.assertEqual(state, "TASK_STATE_COMPLETED")
        self.assertEqual(got["result"]["artifacts"][0]["parts"][0]["data"]["count"], len(FIXTURE_ROWS))

    def test_actor_failure_becomes_failed_task(self):
        response = self.rpc(
            "SendMessage",
            {"message": self.message(data={"query": "ISS", "maxResults": 999})},
        )
        task = response["result"]["task"]
        self.assertEqual(task["status"]["state"], "TASK_STATE_FAILED")
        self.assertIn("FAILED", task["status"]["message"]["parts"][0]["text"])
        self.assertEqual(task["artifacts"], [])

    def test_json_rpc_protocol_errors(self):
        status, _, body = request(self.base + "/a2a", "POST", raw="{not json")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["error"]["code"], -32700)
        status, _, body = request(self.base + "/a2a", "POST", {"jsonrpc": "1.0", "id": 1, "method": "ListTasks"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["error"]["code"], -32600)
        status, _, body = request(self.base + "/a2a", "POST", [])
        self.assertEqual(json.loads(body)["error"]["code"], -32600)

    def test_batch_requests(self):
        batch = [
            {"jsonrpc": "2.0", "id": 1, "method": "ListTasks", "params": {"pageSize": 5}},
            {"jsonrpc": "2.0", "id": 2, "method": "GetTask", "params": {"id": "missing"}},
        ]
        status, _, body = request(self.base + "/a2a", "POST", batch)
        self.assertEqual(status, 200)
        results = json.loads(body)
        self.assertEqual(len(results), 2)
        self.assertIn("result", results[0])
        self.assertEqual(results[1]["error"]["code"], -32001)

    def test_notification_returns_no_content(self):
        status, _, body = request(
            self.base + "/a2a",
            "POST",
            {"jsonrpc": "2.0", "method": "ListTasks", "params": {}},
        )
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")

    def test_task_history_length_and_pagination(self):
        context_id = "ctx-page-1"
        ids = []
        for idx in range(3):
            sent = self.rpc(
                "SendMessage",
                {"message": self.message(data={"query": f"q{idx}", "maxResults": idx + 1}, context_id=context_id)},
            )
            ids.append(sent["result"]["task"]["id"])
        page1 = self.rpc("ListTasks", {"contextId": context_id, "pageSize": 2})
        self.assertEqual(len(page1["result"]["tasks"]), 2)
        self.assertEqual(page1["result"]["totalSize"], 3)
        self.assertTrue(page1["result"]["nextPageToken"])
        page2 = self.rpc("ListTasks", {"contextId": context_id, "pageSize": 2, "pageToken": page1["result"]["nextPageToken"]})
        self.assertEqual(len(page2["result"]["tasks"]), 1)
        self.assertEqual(page2["result"]["nextPageToken"], "")
        got = self.rpc("GetTask", {"id": ids[0], "historyLength": 1})
        self.assertEqual(len(got["result"]["history"]), 1)
        got = self.rpc("GetTask", {"id": ids[0], "historyLength": 0})
        self.assertNotIn("history", got["result"])


class AuthAndConfigTests(unittest.TestCase):
    def setUp(self):
        self.mock = MockApify(("127.0.0.1", 0))
        self.mock_thread = threading.Thread(target=self.mock.serve_forever, daemon=True)
        self.mock_thread.start()
        self.mock_url = f"http://127.0.0.1:{self.mock.server_address[1]}"
        self.httpds = []

    def tearDown(self):
        for httpd in self.httpds:
            httpd.shutdown()
            httpd.server_close()
        self.mock.shutdown()
        self.mock.server_close()

    def make_server(self, token="test-token", bearer_token=""):
        client = server.ApifyClient(
            token=token,
            base_url=self.mock_url,
            actor="benthepythondev~tle-satellite-catalog-scraper",
            timeout=5,
            poll_interval=0.01,
        )
        httpd = server.create_server("127.0.0.1", 0, client=client, public_url="", bearer_token=bearer_token)
        self.httpds.append(httpd)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"

    def test_bearer_token_protects_rpc_and_card_declares_scheme(self):
        httpd, base = self.make_server(bearer_token="s3cret")
        message = {
            "messageId": "m1",
            "role": "ROLE_USER",
            "parts": [{"data": {"query": "ISS", "maxResults": 3}}],
        }
        payload = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": message}}
        status, _, _ = request(base + "/a2a", "POST", payload)
        self.assertEqual(status, 401)
        status, _, _ = request(base + "/a2a", "POST", payload, {"Authorization": "Bearer wrong"})
        self.assertEqual(status, 401)
        status, _, body = request(base + "/a2a", "POST", payload, {"Authorization": "Bearer s3cret"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["result"]["task"]["status"]["state"], "TASK_STATE_COMPLETED")
        status, _, card_body = request(base + "/.well-known/agent-card.json")
        self.assertEqual(status, 200)
        card = json.loads(card_body)
        self.assertIn("bearerAuth", card["securitySchemes"])
        self.assertEqual(card["securitySchemes"]["bearerAuth"]["httpAuthSecurityScheme"]["scheme"], "Bearer")
        self.assertEqual(card["securityRequirements"], [{"schemes": {"bearerAuth": {"list": []}}}])

    def test_missing_apify_token_fails_task_with_actionable_message(self):
        _, base = self.make_server(token="")
        message = {
            "messageId": "m1",
            "role": "ROLE_USER",
            "parts": [{"data": {"query": "ISS", "maxResults": 3}}],
        }
        status, _, body = request(
            base + "/a2a", "POST", {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": message}}
        )
        self.assertEqual(status, 200)
        task = json.loads(body)["result"]["task"]
        self.assertEqual(task["status"]["state"], "TASK_STATE_FAILED")
        self.assertIn("APIFY_TOKEN", task["status"]["message"]["parts"][0]["text"])

    def test_bad_apify_token_is_failed_not_crash(self):
        _, base = self.make_server(token="wrong-token")
        message = {
            "messageId": "m1",
            "role": "ROLE_USER",
            "parts": [{"data": {"query": "ISS", "maxResults": 3}}],
        }
        status, _, body = request(
            base + "/a2a", "POST", {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": message}}
        )
        self.assertEqual(status, 200)
        task = json.loads(body)["result"]["task"]
        self.assertEqual(task["status"]["state"], "TASK_STATE_FAILED")
        self.assertIn("401", task["status"]["message"]["parts"][0]["text"])


class HelperTests(unittest.TestCase):
    def test_build_actor_input_defaults_and_validation(self):
        self.assertEqual(
            server.build_actor_input({}), {"query": "ISS", "maxResults": 3}
        )
        self.assertEqual(
            server.build_actor_input({"maxResults": "25"}),
            {"query": "ISS", "maxResults": 25},
        )
        self.assertEqual(
            server.build_actor_input({"maxResults": None}),
            {"query": "ISS", "maxResults": 3},
        )
        self.assertEqual(
            server.build_actor_input({"query": "  ISS  ", "maxResults": 5}),
            {"query": "ISS", "maxResults": 5},
        )
        self.assertEqual(
            server.build_actor_input({"query": "a" * 300})["query"], "a" * 300
        )
        for bad in (
            {"maxResults": 0},
            {"maxResults": -1},
            {"maxResults": 1001},
            {"maxResults": True},
            {"maxResults": 3.5},
            {"maxResults": "abc"},
            {"maxResults": 3, "unknown": 1},
            {"query": ""},
            {"query": "   "},
            {"query": "a" * 301},
            {"query": 123},
        ):
            with self.assertRaises(server.InvalidParams):
                server.build_actor_input(bad)

    def test_parse_text_extracts_query_and_count(self):
        self.assertEqual(server._parse_text("Find TLE data for Hubble"), {"query": "Hubble"})
        self.assertEqual(server._parse_text("Get TLE records for ISS"), {"query": "ISS"})
        self.assertEqual(server._parse_text("Two-line elements for Starlink"), {"query": "Starlink"})
        self.assertEqual(
            server._parse_text("What is the TLE data for ISS?"),
            {"query": "ISS"},
        )
        self.assertEqual(
            server._parse_text("Show the top 10 TLE records for ISS"),
            {"maxResults": 10, "query": "ISS"},
        )
        self.assertEqual(
            server._parse_text('Show 15 results for "ISS"'),
            {"maxResults": 15, "query": "ISS"},
        )
        self.assertEqual(server._parse_text("maxResults 25"), {"maxResults": 25})
        self.assertEqual(server._parse_text("Limit to 40 satellites"), {"maxResults": 40})
        self.assertEqual(server._parse_text("Show the latest 10 records"), {"maxResults": 10})
        self.assertEqual(server._parse_text("Show me TLE records"), {})
        self.assertEqual(server._parse_text("Summarize the latest 25 records"), {"maxResults": 25})
        self.assertEqual(server._parse_text("Summarize the TLE data for ISS"), {"query": "ISS"})
        self.assertEqual(
            server._parse_text("Check the TLE checksums for Starlink"),
            {"query": "Starlink"},
        )
        self.assertEqual(
            server._parse_text("What is the date range for TLE records matching ISS?"),
            {"query": "ISS"},
        )

    def test_wants_summary(self):
        self.assertTrue(server._wants_summary("Summarize the latest records"))
        self.assertTrue(server._wants_summary("Breakdown of TLE checksums for ISS"))
        self.assertTrue(server._wants_summary("What is the average satellite id for ISS?"))
        self.assertTrue(server._wants_summary("What is the date range for TLE records matching ISS?"))
        self.assertTrue(server._wants_summary("How many records are in the latest 10 rows?"))
        self.assertTrue(server._wants_summary("Check TLE checksum validity for Starlink"))
        self.assertTrue(server._wants_summary("Line length stats for ISS"))
        self.assertFalse(server._wants_summary("Show the latest 10 records"))
        self.assertFalse(server._wants_summary("Find TLE data for Hubble"))
        self.assertFalse(server._wants_summary("Two-line elements for Starlink"))
        self.assertFalse(server._wants_summary("Return TLE records for ISS"))

    def test_tle_checksum_valid(self):
        self.assertTrue(server._tle_checksum_valid(FIXTURE_ROWS[0]["line1"]))
        self.assertTrue(server._tle_checksum_valid(FIXTURE_ROWS[0]["line2"]))
        self.assertFalse(server._tle_checksum_valid("1 " + "0" * 66 + "9"))
        self.assertFalse(server._tle_checksum_valid("short"))
        self.assertIsNone(server._tle_checksum_valid(None))
        self.assertIsNone(server._tle_checksum_valid(""))
        self.assertIsNone(server._tle_checksum_valid("   "))

    def test_summarize_catalog_handles_empty_and_malformed_rows(self):
        summary = server.summarize_catalog([])
        self.assertEqual(summary["result_count"], 0)
        self.assertEqual(summary["dates"], {"count": 0, "earliest": None, "latest": None})
        self.assertEqual(summary["satellite_ids"], {"count": 0, "unique": 0})
        self.assertEqual(summary["name_lengths"], {"count": 0})
        self.assertEqual(summary["line1_lengths"], {"count": 0})
        self.assertEqual(summary["line2_lengths"], {"count": 0})
        self.assertEqual(summary["record_types"], [])
        self.assertEqual(
            summary["tle_checksum"],
            {
                "rows_checked": 0,
                "rows_valid": 0,
                "rows_invalid": 0,
                "line1_valid": 0,
                "line1_invalid": 0,
                "line2_valid": 0,
                "line2_invalid": 0,
            },
        )
        self.assertEqual(summary["missing_fields"], {})
        self.assertIsNone(summary["first_result"])

        valid_l1 = FIXTURE_ROWS[0]["line1"]
        valid_l2 = FIXTURE_ROWS[0]["line2"]
        summary = server.summarize_catalog(
            [
                "not a row",
                {
                    "name": "alpha",
                    "date": "2026-01-02T03:04:05Z",
                    "id": "x",
                    "type": "Tle",
                    "line1": valid_l1,
                    "line2": valid_l2,
                    "satelliteid": "120",
                    "source": "TLE API",
                    "scraped_at": "t",
                },
                {
                    "name": "be",
                    "date": None,
                    "id": "x",
                    "type": "tle",
                    "line1": "short",
                    "line2": valid_l2,
                    "satelliteid": None,
                    "source": None,
                    "scraped_at": None,
                },
            ]
        )
        self.assertEqual(summary["result_count"], 2)
        self.assertEqual(
            summary["dates"],
            {"count": 1, "earliest": "2026-01-02T03:04:05Z", "latest": "2026-01-02T03:04:05Z"},
        )
        self.assertEqual(summary["satellite_ids"], {"count": 1, "unique": 1, "min": 120, "max": 120})
        self.assertEqual(
            summary["name_lengths"],
            {"count": 2, "min": 2.0, "max": 5.0, "mean": 3.5, "median": 3.5},
        )
        self.assertEqual(
            summary["line1_lengths"],
            {"count": 2, "min": 5.0, "max": 69.0, "mean": 37.0, "median": 37.0},
        )
        self.assertEqual(
            summary["line2_lengths"],
            {"count": 2, "min": 69.0, "max": 69.0, "mean": 69.0, "median": 69.0},
        )
        self.assertEqual(summary["record_types"], [{"type": "tle", "results": 2, "share": 1.0}])
        self.assertEqual(
            summary["tle_checksum"],
            {
                "rows_checked": 2,
                "rows_valid": 1,
                "rows_invalid": 1,
                "line1_valid": 1,
                "line1_invalid": 1,
                "line2_valid": 2,
                "line2_invalid": 0,
            },
        )
        self.assertEqual(summary["first_result"]["name"], "alpha")
        self.assertEqual(
            summary["missing_fields"],
            {"date": 1, "satelliteid": 1, "scraped_at": 1, "source": 1},
        )

    def test_validate_card(self):
        card = json.loads((ROOT / "agent-card.json").read_text(encoding="utf-8"))
        self.assertEqual(generate_card.validate_card(card), [])
        broken = json.loads(json.dumps(card))
        broken["supportedInterfaces"][0]["protocolBinding"] = "REST"
        broken["skills"] = []
        errors = generate_card.validate_card(broken)
        self.assertTrue(any("protocolBinding" in e for e in errors))
        self.assertTrue(any("skills" in e for e in errors))
