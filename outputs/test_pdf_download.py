import json, threading, time, unittest, urllib.request
import urllib.parse
import mtg_art_picker_web as web

class PdfDownloadTests(unittest.TestCase):
    def test_download_printable_pdf(self):
        server = web.ThreadingHTTPServer(('127.0.0.1', 0), web.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}/api/'
        def request(path, payload=None):
            body = json.dumps(payload).encode() if payload else None
            return urllib.request.urlopen(url + path, body, timeout=10)
        for name in ('cards', 'Gaea’s Cradle – 日本語'):
            with self.subTest(name=name):
                payload = dict(filename=name, print_items=[dict(kind='list', title='Deck',
                    entries=[dict(name='Forest', quantity=20)])])
                with request('start-pdf', payload) as response:
                    op = json.load(response)['operation_id']
                self.addCleanup(web.OPERATIONS.pop, op, None)
                for _ in range(200):
                    with request('operation?id=' + op) as response:
                        status = json.load(response)
                    if status['state'] != 'running':
                        break
                    time.sleep(.05)
                self.assertEqual(status['state'], 'done', status)
                self.assertEqual(status['filename'], name + '.pdf')
                with request('pdf-download?id=' + op) as response:
                    self.assertEqual(response.getheader('Content-Type'), 'application/pdf')
                    self.assertTrue(response.read().startswith(b'%PDF-'))
                    disposition = response.getheader('Content-Disposition')
                    disposition.encode('ascii')
                    if name.isascii():
                        self.assertIn(f'filename="{name}.pdf"', disposition)
                    else:
                        self.assertIn("filename*=UTF-8''" + urllib.parse.quote(name + '.pdf'), disposition)
