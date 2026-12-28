"""Read-only local artifact browsing and bounded previews. No file execution."""
import csv
import io
import json
import ntpath
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time
import zipfile
import xml.etree.ElementTree as ET


class ArtifactError(Exception):
    def __init__(self, status, message): self.status,self.message=status,message


MIMES={'.png':'image/png','.jpg':'image/jpeg','.jpeg':'image/jpeg','.gif':'image/gif','.webp':'image/webp','.avif':'image/avif','.bmp':'image/bmp','.svg':'image/svg+xml',
       '.pdf':'application/pdf','.html':'text/html; charset=utf-8','.htm':'text/html; charset=utf-8',
       '.mp4':'video/mp4','.webm':'video/webm','.mov':'video/quicktime','.mp3':'audio/mpeg','.m4a':'audio/mp4','.wav':'audio/wav','.ogg':'audio/ogg'}
TEXT={'.txt','.md','.markdown','.json','.jsonl','.csv','.tsv','.log','.py','.js','.mjs','.cjs','.css','.xml','.yaml','.yml','.toml','.ini','.ps1','.bat','.sql','.sh','.c','.cpp','.h','.rs','.go','.java','.tsx','.ts','.jsx','.tex'}
TEXT_BYTES=1024*1024
TEXT_CHARS=200000

def content_type(path):
    extension=path.suffix.lower()
    return MIMES.get(extension,'text/plain; charset=utf-8' if extension in TEXT else 'application/octet-stream')


def known_roots():
    home=Path.home()
    roots={'downloads':home/'Downloads','desktop':home/'Desktop','documents':home/'Documents'}
    if os.name=='nt':
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders') as key:
                for name,value in [('downloads','{374DE290-123F-4565-9164-39C4925E467B}'),('desktop','Desktop'),('documents','Personal')]:
                    try:roots[name]=Path(os.path.expandvars(winreg.QueryValueEx(key,value)[0]))
                    except OSError:pass
        except OSError:pass
    return roots


def local_path(value):
    if not isinstance(value,str) or not value or len(value)>4096 or '\x00' in value:
        raise ArtifactError(400,'Enter a valid local path.')
    if value.startswith(('\\\\','//')):
        raise ArtifactError(400,'Choose a local desktop file; network and device paths are not supported.')
    # Reject NTFS alternate streams and Win32 device aliases, including nested aliases.
    tail=ntpath.splitdrive(value)[1]
    if ':' in tail:
        raise ArtifactError(400,'Alternate data streams are not supported.')
    for part in re.split(r'[\\/]',tail):
        if part not in ('','.','..') and (part.endswith((' ','.')) or re.fullmatch(r'(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?',part)):
            raise ArtifactError(400,'Choose a regular file or folder.')
    return Path(value)


def kind(path):
    extension=path.suffix.lower()
    mime=MIMES.get(extension,'')
    if extension in ('.html','.htm'):return 'html'
    if extension=='.pdf':return 'pdf'
    if mime.startswith('image/'):return 'image'
    if mime.startswith('video/'):return 'video'
    if mime.startswith('audio/'):return 'audio'
    if extension in ('.csv','.tsv','.xlsx'):return 'table'
    if extension in ('.docx','.pptx'):return 'office'
    if extension in TEXT:return 'text'
    return 'download'


def read_text(stream, size):
    raw=stream.read(TEXT_BYTES)
    if raw.startswith((b'\xff\xfe',b'\xfe\xff')):text=raw.decode('utf-16',errors='replace')
    else:text=raw.decode('utf-8-sig',errors='replace')
    return text[:TEXT_CHARS], size>len(raw) or len(text)>TEXT_CHARS


def office_preview(stream, extension):
    with zipfile.ZipFile(stream) as archive:
        infos=archive.infolist()
        if len(infos)>10000 or sum(i.file_size for i in infos)>64*1024*1024 or any(i.file_size>16*1024*1024 for i in infos):
            raise ArtifactError(413,'This document is too large for a quick preview. Download the original to open it.')
        names=archive.namelist()
        def xml(name):return ET.fromstring(archive.read(name))
        if extension=='.docx':
            root=xml('word/document.xml')
            paragraphs=[''.join(t.text or '' for t in p.iter() if t.tag.endswith('}t')) for p in root.iter() if p.tag.endswith('}p')]
            text='\n\n'.join(paragraphs)
            return {'kind':'text','text':text[:TEXT_CHARS],'truncated':len(text)>TEXT_CHARS,'note':'Word text preview · formatting and images are in the original.'}
        if extension=='.pptx':
            slides=sorted((n for n in names if re.fullmatch(r'ppt/slides/slide\d+\.xml',n)),key=lambda n:int(re.search(r'slide(\d+)',n).group(1)))
            parts=[]
            for i,name in enumerate(slides[:100]):
                texts=[t.text or '' for t in xml(name).iter() if t.tag.endswith('}t')]
                parts.append('Slide '+str(i+1)+'\n'+'\n'.join(texts))
            text='\n\n'.join(parts)
            return {'kind':'text','text':text[:TEXT_CHARS],'truncated':len(slides)>100 or len(text)>TEXT_CHARS,'note':'PowerPoint text preview · slide layout is in the original.'}
        shared=[]
        if 'xl/sharedStrings.xml' in names:
            shared=[''.join(t.text or '' for t in item.iter() if t.tag.endswith('}t')) for item in xml('xl/sharedStrings.xml')]
        sheets=sorted(n for n in names if re.fullmatch(r'xl/worksheets/sheet\d+\.xml',n))
        if not sheets:raise ArtifactError(422,'No worksheet was found in this file.')
        rows=[];truncated=False
        for item in xml(sheets[0]).iter():
            if not item.tag.endswith('}row'):continue
            if len(rows)>=100:truncated=True;break
            values=['']*20
            for index,cell in enumerate(item,1):
                ref=cell.attrib.get('r','');column=0
                for letter in re.sub('[^A-Z]','',ref):column=column*26+ord(letter)-64
                if not ref:column=index
                if column<1 or column>20:truncated=True;continue
                text=''.join(t.text or '' for t in cell if t.tag.endswith('}v'))
                if cell.attrib.get('t')=='s':text=shared[int(text)] if text.isdigit() and int(text)<len(shared) else ''
                elif cell.attrib.get('t')=='inlineStr':text=''.join(t.text or '' for t in cell.iter() if t.tag.endswith('}t'))
                values[column-1]=text[:2000]
            while values and not values[-1]:values.pop()
            rows.append(values)
        return {'kind':'table','rows':rows,'truncated':truncated,'note':'Worksheet values preview · first sheet file, up to 100 rows / 20 columns. Formulas are not recalculated.'}


class Artifacts:
    def __init__(self, roots=None):
        self.roots={key:Path(value).resolve() for key,value in (roots or known_roots()).items()}
        self.lock=threading.RLock()
        self.grants={}

    def folder(self, root, relative=''):
        if root not in self.roots:raise ArtifactError(400,'Unknown location.')
        if not isinstance(relative,str):raise ArtifactError(400,'Invalid folder.')
        rel=local_path(relative) if relative else Path('.')
        if rel.is_absolute() or ntpath.splitdrive(relative)[0]:raise ArtifactError(400,'Use a folder within the selected location.')
        base=self.roots[root]
        target=(base/rel).resolve(strict=True)
        if not target.is_relative_to(base):raise ArtifactError(403,'This folder points outside the selected location. Use Open by path for a specific file.')
        return target

    def listing(self, root='downloads', relative='', query='', offset=0):
        folder=self.folder(root,relative)
        if not folder.is_dir():raise ArtifactError(400,'Choose a folder.')
        query=str(query)[:200].casefold()
        offset=max(0,min(int(offset),10000));entries=[];limited=False
        for index,path in enumerate(folder.iterdir()):
            if index>=10000:limited=True;break
            if query and query not in path.name.casefold():continue
            try:
                resolved=path.resolve(strict=True)
                if not resolved.is_relative_to(self.roots[root]):continue
                info=resolved.stat();directory=stat.S_ISDIR(info.st_mode)
                if not directory and not stat.S_ISREG(info.st_mode):continue
                entries.append({'name':path.name,'path':str(path.relative_to(self.roots[root])).replace('\\','/'),
                                'directory':directory,'size':info.st_size if not directory else None,
                                'modified':info.st_mtime,'kind':'folder' if directory else kind(path)})
            except (OSError,ValueError):continue
        entries.sort(key=lambda row:(not row['directory'],-row['modified'],row['name'].casefold()))
        return {'root':root,'path':'' if folder==self.roots[root] else str(folder.relative_to(self.roots[root])).replace('\\','/'),
                'location':str(folder),'roots':[{'id':key,'name':key.title()} for key in self.roots],
                'entries':entries[offset:offset+100],'total':len(entries),'more':offset+100<len(entries),'limited':limited}

    def select(self, body):
        if body.get('absolute'):
            path=local_path(body['absolute'])
            if not path.is_absolute():raise ArtifactError(400,'Enter the full desktop file path, including its drive.')
            path=path.resolve(strict=True)
        else:path=self.folder(body.get('root','downloads'),body.get('path',''))
        if os.name=='nt' and str(path).startswith('\\\\'):raise ArtifactError(400,'Network files are not supported.')
        # Open once to verify readability and a regular file, rather than granting a directory.
        if not path.is_file():raise ArtifactError(400,'Select a file, not a folder.')
        with path.open('rb') as stream:info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):raise ArtifactError(400,'Select a regular file.')
        token=secrets.token_urlsafe(24)
        with self.lock:
            now=time.time()
            self.grants={key:grant for key,grant in self.grants.items() if grant['expires']>now}
            if len(self.grants)>=512:self.grants.pop(next(iter(self.grants)))
            self.grants[token]={'path':path,'size':info.st_size,'mtime':info.st_mtime_ns,'identity':(info.st_dev,info.st_ino),'expires':now+3600}
        preview=kind(path)
        note=''
        if (preview=='html' and info.st_size>2*1024*1024) or (preview=='image' and info.st_size>32*1024*1024):
            preview='download';note='This file is too large for an inline preview. Open or download the original.'
        return {'id':token,'name':path.name,'path':str(path),'size':info.st_size,'modified':info.st_mtime,
                'kind':preview,'note':note,'mime':content_type(path)}

    def open(self, token):
        with self.lock:grant=self.grants.get(token)
        if not grant or grant['expires']<time.time():raise ArtifactError(410,'This file link expired. Select the file again.')
        path=grant['path']
        if path.resolve(strict=True)!=path:raise ArtifactError(409,'The file location changed. Select it again.')
        stream=path.open('rb')
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size!=grant['size'] or info.st_mtime_ns!=grant['mtime'] or (info.st_dev,info.st_ino)!=grant['identity']:
            stream.close();raise ArtifactError(409,'The file changed. Select it again to view the latest version.')
        return stream,path,info

    def preview(self, token):
        stream,path,info=self.open(token)
        with stream:
            extension=path.suffix.lower()
            if extension in ('.docx','.pptx','.xlsx'):
                try:return office_preview(stream,extension)
                except (zipfile.BadZipFile,ET.ParseError,KeyError,ValueError):raise ArtifactError(422,'This document could not be previewed. Download the original to open it.')
            if extension not in TEXT:raise ArtifactError(415,'This file uses the original-file viewer.')
            text,truncated=read_text(stream,info.st_size)
            if extension in ('.csv','.tsv'):
                rows=[]
                try:
                    for index,row in enumerate(csv.reader(io.StringIO(text),delimiter='\t' if extension=='.tsv' else ',')):
                        if index>=100:truncated=True;break
                        if len(row)>30 or any(len(cell)>2000 for cell in row):truncated=True
                        rows.append([cell[:2000] for cell in row[:30]])
                except csv.Error:
                    return {'kind':'text','text':text,'truncated':truncated,'note':'Table parsing unavailable · showing text / source.'}
                return {'kind':'table','rows':rows,'truncated':truncated,'note':'Table preview · up to 100 rows / 30 columns.'}
            if extension=='.json' and not truncated:
                try:text=json.dumps(json.loads(text),indent=2,ensure_ascii=False)
                except ValueError:pass
            return {'kind':'text','text':text[:TEXT_CHARS],'truncated':truncated or len(text)>TEXT_CHARS,'note':'Text / source preview'}


def byte_range(value,size):
    if value is None:return 0,size-1,False
    match=re.fullmatch(r'bytes=(\d*)-(\d*)',value)
    if not match or not any(match.groups()) or size==0:raise ArtifactError(416,'Requested byte range is unavailable.')
    start,end=match.groups()
    if not start:
        length=int(end)
        if length<=0:raise ArtifactError(416,'Requested byte range is unavailable.')
        start=max(0,size-length);end=size-1
    else:start=int(start);end=min(int(end),size-1) if end else size-1
    if start>=size or end<start:raise ArtifactError(416,'Requested byte range is unavailable.')
    return start,end,True
