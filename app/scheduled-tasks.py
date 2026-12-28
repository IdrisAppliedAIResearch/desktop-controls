"""OpenCode's local schedule CLI. Read JSON from a file or stdin, never a shell command."""
import argparse
import json
from pathlib import Path
import sys
import urllib.request
import urllib.error
import uuid

BASE='http://127.0.0.1:4098'

def call(path,body=None):
    headers={'Content-Type':'application/json'}
    if body is not None:
        with urllib.request.urlopen(BASE+'/api/status',timeout=10) as response: token=json.load(response)['csrf']
        headers.update({'Origin':BASE,'X-Control-Token':token})
    req=urllib.request.Request(BASE+path,data=json.dumps(body).encode() if body is not None else None,headers=headers)
    try:
        with urllib.request.urlopen(req,timeout=20) as response:return json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(json.load(exc).get('error',str(exc))) from None

def main():
    parser=argparse.ArgumentParser(description='Manage scheduled OpenCode jobs on this desktop.')
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('list')
    for command in ['create','update']:
        p=sub.add_parser(command);p.add_argument('--file',required=True,help='JSON path, or - for stdin')
    for command in ['pause','resume','run-now']:
        p=sub.add_parser(command);p.add_argument('id');p.add_argument('--request-id')
    args=parser.parse_args()
    if args.command=='list':result=call('/api/schedules')
    elif args.command in ('create','update'):
        raw=sys.stdin.read() if args.file=='-' else Path(args.file).read_text(encoding='utf-8-sig')
        body=json.loads(raw);body['action']=args.command
        if args.command=='create':body.setdefault('request_id',str(uuid.uuid4()))
        result=call('/api/schedules',body)
    else:result=call('/api/schedules',{'action':args.command.replace('-','_'),'id':args.id,'request_id':args.request_id or str(uuid.uuid4())})
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':
    try:main()
    except Exception as exc:print('Schedule error: '+str(exc),file=sys.stderr);sys.exit(1)
