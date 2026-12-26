"""The image API (/v1/images/generations, /v1/images/edits) on the real service with the fake Codex CLI."""
import base64, http.client, json, os, sqlite3, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_integration as ti  # noqa: E402

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
GEN, EDIT = "/v1/images/generations", "/v1/images/edits"


def multipart(fields, files):
    out = b""
    for k, v in fields.items():
        out += f'--XbX\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for k, v in files:
        out += f'--XbX\r\nContent-Disposition: form-data; name="{k}"; filename="a.png"\r\nContent-Type: image/png\r\n\r\n'.encode() + v + b"\r\n"
    return out + b"--XbX--\r\n", "multipart/form-data; boundary=XbX"


@unittest.skipIf(sys.platform == "win32", "needs the app-server engine")
class Base(unittest.TestCase):
    setUpClass = classmethod(ti.Service.setUpClass.__func__)
    tearDownClass = classmethod(ti.Service.tearDownClass.__func__)
    url, get = classmethod(ti.Service.url.__func__), classmethod(ti.Service.get.__func__)

    def call(self, path, body, ctype="application/json", key="cx-test", chunked=False):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        send = iter([body[:50], body[50:]]) if chunked else body
        c.request("POST", path, send, {"Content-Type": ctype, "Authorization": "Bearer " + key}, encode_chunked=chunked)
        r = c.getresponse()
        d = json.loads(r.read())
        c.close()
        return r.status, d

    def refused(self, status, code, path, body, *a):
        got, d = self.call(path, body, *a)
        self.assertEqual((got, d["error"].get("code")), (status, code), d)
        self.assertNotIn("data", d)
        return d["error"]["message"]

    def rows(self):
        db = sqlite3.connect(os.path.join(self.home, "state.db"))
        try:
            return db.execute("SELECT role, model, mode, status, imgs FROM requests ORDER BY id").fetchall()
        finally:
            db.close()


class ImagesTest(Base):
    def test_generate(self):
        st, d = self.call(GEN, {"model": "codex-image", "prompt": "a red apple", "n": 1, "size": "1024x1024",
                                "quality": "low", "response_format": "b64_json"})
        self.assertEqual(st, 200, d)
        self.assertEqual(base64.b64decode(d["data"][0]["b64_json"]), PNG)
        self.assertEqual((d["size"], d["output_format"], len(d["data"])), ("1x1", "png", 1))
        self.assertEqual(d["data"][0]["revised_prompt"], "inputs=0 a red apple")
        self.assertIn(("image", "codex-image", "generate", "ok", 0), self.rows())

    def test_generate_reads_the_saved_file_and_needs_no_text(self):
        for trigger in ("FAKE_SAVED", "FAKE_NOTEXT"):
            st, d = self.call(GEN, {"prompt": trigger})
            self.assertEqual(st, 200, d)
            self.assertEqual(base64.b64decode(d["data"][0]["b64_json"]), PNG)
        self.refused(502, "image_failed", GEN, {"prompt": "FAKE_ELSEWHERE"})  # a file outside Codex's image folder

    def test_edit_multipart(self):
        tricky = PNG + b"\r\n\n\r--Xb\r\n\r\n"  # line ends and half a boundary inside the file
        for files, n in (([("image", tricky)], 1), ([("image[]", PNG), ("image[]", PNG)], 2)):
            for chunked in (False, True):
                body, ctype = multipart({"model": "codex-image", "prompt": "make it blue é", "n": "1"}, files)
                st, d = self.call(EDIT, body, ctype, chunked=chunked)
                self.assertEqual(st, 200, d)
                self.assertEqual(d["data"][0]["revised_prompt"], f"inputs={n} make it blue é")
        self.assertIn(("image", "codex-image", "edit", "ok", 2), self.rows())

    def test_edit_json(self):
        url = "data:image/png;base64," + base64.b64encode(PNG).decode()
        for extra, n in (({"image": url}, 1), ({"images": [{"image_url": url}, {"image_url": {"url": url}}]}, 2)):
            st, d = self.call(EDIT, dict(extra, prompt="x"))
            self.assertEqual(st, 200, d)
            self.assertEqual(d["data"][0]["revised_prompt"], f"inputs={n} x")

    def test_key(self):
        before = len(self.rows())
        for path in (GEN, EDIT):
            self.refused(401, "invalid_api_key", path, {"prompt": "x"}, "application/json", "wrong")
        self.assertEqual(len(self.rows()), before)

    def test_unsupported(self):
        for extra, param in (({"n": 2}, "n"), ({"stream": True}, "stream"), ({"response_format": "url"}, "response_format"),
                             ({"output_format": "webp"}, "output_format"), ({"size": "big"}, "size"),
                             ({"background": "pink"}, "background")):
            self.refused(400, "unsupported_option", GEN, dict(extra, prompt="x"))
            self.assertEqual(self.call(GEN, dict(extra, prompt="x"))[1]["error"]["param"], param)
        self.refused(400, "model_not_found", GEN, {"prompt": "x", "model": "gpt-6-sol"})
        self.refused(400, "missing_prompt", GEN, {})
        self.refused(400, "missing_image", EDIT, {"prompt": "x"})
        self.refused(400, "invalid_image", EDIT, {"prompt": "x", "image": base64.b64encode(b"hello").decode()})
        self.refused(400, "unsupported_option", EDIT, {"prompt": "x", "image": "https://example.com/a.png"})
        body, ctype = multipart({"prompt": "x"}, [("image", PNG), ("mask", PNG)])
        self.refused(400, "unsupported_option", EDIT, body, ctype)
        self.refused(400, "invalid_body", GEN, b"{nope")

    def test_codex_errors(self):
        self.assertIn("not allowed", self.refused(400, "content_policy_violation", GEN, {"prompt": "FAKE_REFUSE"}))
        self.assertIn("no image tool", self.refused(502, "image_failed", GEN, {"prompt": "FAKE_NOIMAGE"}))
        self.assertIn("2027", self.refused(429, "usage_limit_reached", GEN, {"prompt": "FAKE_IMGLIMIT"}))
        self.assertEqual(self.call(GEN, {"prompt": "x"})[0], 200)  # the image tool's own limit doesn't mark the account

    def test_timeout(self):
        self.refused(504, "timeout", GEN, {"prompt": "FAKE_HANG"})

    def test_listed_but_no_chat_model(self):
        ms = self.get("/v1/models")["data"]
        m = next(x for x in ms if x["id"] == "codex-image")
        self.assertEqual(m["output_modalities"], ["image"])
        self.assertEqual(ms[0]["id"], "os3-router")
        self.assertEqual(self.get("/v1/models/codex-image")["id"], "codex-image")
        self.assertNotIn("codex-image", [x["slug"] for x in self.get("/api/models")])
        for stream in (False, True):
            self.refused(400, "not_a_chat_model", "/v1/chat/completions",
                         {"model": "codex-image", "stream": stream, "messages": [{"role": "user", "content": "hi"}]})
        st, d = self.call("/v1/chat/completions", {"model": "os3-router", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(st, 200, d)


class ImagesLimitTest(Base):
    def test_usage_limit(self):
        self.assertIn("9:11 PM", self.refused(429, "usage_limit_reached", GEN, {"prompt": "FAKE_LIMIT"}))
        self.refused(429, "usage_limit_reached", GEN, {"prompt": "x"})  # known now: Codex isn't asked again
        self.assertEqual({r[3] for r in self.rows()}, {"limit"})


class ImagesSignedOutTest(Base):
    def test_signed_out(self):
        self.assertIn("Sign in again", self.refused(503, "codex_signed_out", GEN, {"prompt": "FAKE_SIGNEDOUT"}))
        self.refused(503, "codex_signed_out", GEN, {"prompt": "x"})


if __name__ == "__main__":
    unittest.main()
