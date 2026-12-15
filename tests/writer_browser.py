"""Run with python -X utf8 tests/writer_browser.py. Uses only synthetic manuscripts and a temporary profile."""
from contextlib import closing
import json
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from zipfile import ZipFile, is_zipfile

from writer_cdp import browser, wait

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from backend.library import server


def page(b,base,path):
    b.cmd("Page.navigate",url=base+"/"+path)
    b.when("document.readyState==='complete' && location.hash==="+json.dumps(path))
    b.eval("window.q=s=>document.querySelector(s);window.qa=s=>[...document.querySelectorAll(s)];true")


def field(b,selector,value,event="input"):
    b.eval(f"""(()=>{{const el=q({json.dumps(selector)});el.value={json.dumps(value)};
        el.dispatchEvent(new Event('{event}',{{bubbles:true}}))}})()""")


def load_doc(b):
    return b.eval("fetch('/api/library/drafts/'+new URLSearchParams(location.hash.split('?')[1]).get('draft')).then(r=>r.json())")


def saved(b):
    b.when("q('#save-state').innerText==='已保存'")
    return load_doc(b)


def new_draft(b,base,name):
    page(b,base,"#write")
    b.click("#draft-new")
    b.when("q('#draft-editor:not([hidden]) .paragraph')")
    field(b,"#draft-title",name)
    return b.eval("location.hash")


def heading(b,name,level=1):
    b.click("#draft-heading")
    field(b,"#draft-dialog input",name)
    field(b,"#draft-dialog select",level,"change")
    b.click("#draft-dialog-body button","插入章节")
