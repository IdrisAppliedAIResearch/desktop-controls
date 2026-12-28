import importlib.util
import json
from pathlib import Path
import os
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error
import zipfile
from under_test import APP

spec=importlib.util.spec_from_file_location('control',APP/'phone-control.py')
control=importlib.util.module_from_spec(spec);spec.loader.exec_module(control)
m=control.artifact_module


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.base=Path(self.temp.name);self.root=self.base/'downloads';self.root.mkdir()
        self.store=m.Artifacts({'downloads':self.root})
        (self.root/'hello.txt').write_text('hello <script>alert(1)</script>',encoding='utf-8')
    def tearDown(self):self.temp.cleanup()
    def select(self,name):return self.store.select({'root':'downloads','path':name})
    def test_listing_and_search(self):
        (self.root/'folder').mkdir();(self.root/'日本語.json').write_text('{}')
        rows=self.store.listing()['entries'];self.assertTrue(rows[0]['directory']);self.assertEqual(self.store.listing(query='HELLO')['total'],1)
    def test_pagination(self):
        for i in range(105):(self.root/f'item{i:03}.txt').touch()
        first=self.store.listing();second=self.store.listing(offset=100)
        self.assertEqual(len(first['entries']),100);self.assertTrue(first['more']);self.assertEqual(len(second['entries']),6)
    def test_traversal_rejected(self):
        (self.base/'outside.txt').write_text('outside')
        with self.assertRaises(m.ArtifactError):self.store.select({'root':'downloads','path':'../outside.txt'})
        with self.assertRaises(m.ArtifactError):self.store.folder('downloads',str(self.base))
    def test_specific_absolute_file_allowed(self):
        path=self.base/'chosen.txt';path.write_text('chosen');result=self.store.select({'absolute':str(path)})
        self.assertEqual(self.store.preview(result['id'])['text'],'chosen')
    def test_devices_network_and_streams_rejected(self):
        for path in (r'\\server\share\a.txt',r'\\?\C:\a.txt',r'C:\file.txt:secret',r'C:\NUL',r'C:\folder\COM1.txt',r'C:\trailing.\x'):
            with self.subTest(path=path),self.assertRaises(m.ArtifactError):m.local_path(path)
    def test_directory_and_unknown_grant_rejected(self):
        with self.assertRaises(m.ArtifactError):self.store.select({'absolute':str(self.root)})
        with self.assertRaises(m.ArtifactError):self.store.open('not-a-grant')
    def test_modified_and_deleted_files(self):
        token=self.select('hello.txt')['id'];(self.root/'hello.txt').write_text('changed')
        with self.assertRaises(m.ArtifactError):self.store.open(token)
        token=self.select('hello.txt')['id'];(self.root/'hello.txt').unlink()
        with self.assertRaises(FileNotFoundError):self.store.open(token)
    def test_expiry(self):
        token=self.select('hello.txt')['id'];self.store.grants[token]['expires']=0
        with self.assertRaises(m.ArtifactError):self.store.open(token)
    def test_text_is_literal_and_bounded(self):
        self.assertIn('<script>',self.store.preview(self.select('hello.txt')['id'])['text'])
        (self.root/'big.txt').write_text('x'*1100000);preview=self.store.preview(self.select('big.txt')['id'])
        self.assertTrue(preview['truncated']);self.assertEqual(len(preview['text']),200000)
    def test_utf16_and_json(self):
        (self.root/'utf.txt').write_text('こんにちは',encoding='utf-16');self.assertEqual(self.store.preview(self.select('utf.txt')['id'])['text'],'こんにちは')
        (self.root/'a.json').write_text('{"ok":true}');self.assertIn('\n',self.store.preview(self.select('a.json')['id'])['text'])
    def test_csv_quotes_and_bounds(self):
        (self.root/'a.csv').write_text('name,value\n"one,two",3\n');data=self.store.preview(self.select('a.csv')['id']);self.assertEqual(data['rows'][1],['one,two','3'])
        (self.root/'large.csv').write_text('a,b\n'*200);self.assertTrue(self.store.preview(self.select('large.csv')['id'])['truncated'])
    def test_office_text_and_cells(self):
        with zipfile.ZipFile(self.root/'a.docx','w') as z:z.writestr('word/document.xml','<w:document xmlns:w="w"><w:p><w:r><w:t>Word content</w:t></w:r></w:p></w:document>')
        self.assertEqual(self.store.preview(self.select('a.docx')['id'])['text'],'Word content')
        with zipfile.ZipFile(self.root/'a.pptx','w') as z:z.writestr('ppt/slides/slide1.xml','<p xmlns:a="a"><a:t>Slide content</a:t></p>')
        self.assertIn('Slide content',self.store.preview(self.select('a.pptx')['id'])['text'])
        with zipfile.ZipFile(self.root/'a.xlsx','w') as z:z.writestr('xl/worksheets/sheet1.xml','<worksheet xmlns="x"><row><c r="A1"><v>42</v></c><c r="C1" t="inlineStr"><is><t>hello</t></is></c></row></worksheet>')
        self.assertEqual(self.store.preview(self.select('a.xlsx')['id'])['rows'],[['42','','hello']])
    def test_bad_office_file(self):
        (self.root/'bad.docx').write_bytes(b'broken')
        with self.assertRaises(m.ArtifactError):self.store.preview(self.select('bad.docx')['id'])
    def test_large_office_archive_rejected(self):
        with zipfile.ZipFile(self.root/'many.docx','w') as z:
            for i in range(10001):z.writestr(str(i),'')
        with self.assertRaises(m.ArtifactError):self.store.preview(self.select('many.docx')['id'])
    def test_ranges(self):
        self.assertEqual(m.byte_range('bytes=2-5',10),(2,5,True));self.assertEqual(m.byte_range('bytes=-3',10),(7,9,True));self.assertEqual(m.byte_range('bytes=8-',10),(8,9,True));self.assertEqual(m.byte_range(None,0),(0,-1,False))
        for value in ('bytes=20-','bytes=7-2','bytes=0-1,4-5','bytes=-0'):
            with self.assertRaises(m.ArtifactError):m.byte_range(value,10)
    def test_live_http_file_routes(self):
        controller=control.Controller(object(),self.base/'jobs.json')
        server=control.Server(('127.0.0.1',0),controller,[],artifacts=self.store)
        host='127.0.0.1:'+str(server.server_port);server.hosts.add(host)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        def call(path,body=None,method=None,headers=None):
            defaults={'Origin':'http://'+host,'Content-Type':'application/json','X-Control-Token':controller.csrf};defaults.update(headers or {})
            req=urllib.request.Request('http://'+host+path,data=json.dumps(body).encode() if body is not None else None,method=method,headers=defaults)
            try:
                with urllib.request.urlopen(req) as r:return r.status,dict(r.headers),r.read()
            except urllib.error.HTTPError as r:return r.code,dict(r.headers),r.read()
        try:
            body={'root':'downloads','path':'hello.txt'}
            self.assertEqual(call('/api/artifacts/select',body,headers={'Origin':'http://evil.test'})[0],403)
            code,_,raw=call('/api/artifacts/select',body);self.assertEqual(code,200);token=json.loads(raw)['id']
            code,headers,raw=call('/api/artifacts/file?id='+token,headers={'Range':'bytes=0-4'});self.assertEqual(code,206);self.assertEqual(raw,b'hello');self.assertEqual(headers['Content-Range'],'bytes 0-4/31')
            code,headers,raw=call('/api/artifacts/file?id='+token,method='HEAD');self.assertEqual(code,200);self.assertEqual(raw,b'')
            code,headers,raw=call('/api/artifacts/file?id='+token+'&download=1');self.assertEqual(raw,b'hello <script>alert(1)</script>');self.assertIn('attachment',headers['Content-Disposition'])
            (self.root/'page.html').write_text('<script>parent.alert(1)</script>')
            _,_,raw=call('/api/artifacts/select',{'root':'downloads','path':'page.html'});html_id=json.loads(raw)['id']
            _,headers,_=call('/api/artifacts/file?id='+html_id);self.assertIn('sandbox allow-scripts',headers['Content-Security-Policy']);self.assertNotIn('allow-same-origin',headers['Content-Security-Policy']);self.assertIn("connect-src 'none'",headers['Content-Security-Policy'])
            self.assertEqual(call('/api/artifacts/list?path=..')[0],403)
            self.assertEqual(call('/api/artifacts/file?id=missing')[0],410)
        finally:server.shutdown();server.server_close();thread.join();controller.pool.shutdown()


if __name__=='__main__':unittest.main(verbosity=2)
