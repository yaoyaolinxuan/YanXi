from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import ProxyHandler, build_opener


import time
import websocket

def wait(fn, seconds=12):
    until=time.monotonic()+seconds
    err=None
    while time.monotonic()<until:
        try:
            result=fn()
            if result:
                return result
        except (RuntimeError, OSError, websocket.WebSocketException) as e:
            err=e
        time.sleep(.1)
    raise RuntimeError(f"Timeout waiting for {fn}: {err}")

class Browser:
    def __init__(self, socket):
        self.socket=socket
        self.index=0
        self.errors=[]
        self.bad_assets=[]
        self.cmd('Network.enable')
        self.cmd('Runtime.enable')
        self.cmd('Page.enable')
        self.cmd('DOM.enable')

    def cmd(self, method, **params):
        self.index+=1
        self.socket.send(json.dumps({'id':self.index,'method':method,'params':params}))
        while True:
            message=json.loads(self.socket.recv())
            if message.get('method')=='Page.javascriptDialogOpening' and getattr(self,'confirm',False):
                self.socket.send(json.dumps({'id':-1,'method':'Page.handleJavaScriptDialog','params':{'accept':True}}))
            if message.get('method')=='Network.responseReceived':
                response=message['params']['response']
                if response['status']>=400 and '/api/' not in response['url']:
                    self.bad_assets.append((response['status'],response['url']))
            if message.get('method')=='Runtime.exceptionThrown':
                details=message['params']['exceptionDetails']
                self.errors.append(details.get('exception',{}).get('description',details['text']))
            if message.get('id')==self.index:
                if 'error' in message:
                    raise RuntimeError(message['error'])
                return message['result']

    def eval(self, expression):
        reply=self.cmd('Runtime.evaluate',expression=expression,returnByValue=True,awaitPromise=True)
        if 'exceptionDetails' in reply:
            raise RuntimeError(reply['exceptionDetails'].get('exception',{}).get('description', str(reply)))
        return reply['result'].get('value')

    def when(self, expression, seconds=12):
        try:
            return wait(lambda: self.eval("Boolean(" + expression + ")"),seconds)
        except RuntimeError as e:
            raise AssertionError(f"{expression}\n{self.eval('document.body.innerText.slice(0,1500)')}\n{self.errors}") from e

    def click(self, selector, text=None):
        self.when(f"""[...document.querySelectorAll({json.dumps(selector)})].some(n => !n.closest('[hidden]') && !n.disabled && ({json.dumps(text)} === null || n.textContent.includes({json.dumps(text)})))""")
        return self.eval(f"""[...document.querySelectorAll({json.dumps(selector)})].find(n => !n.closest('[hidden]') && !n.disabled && ({json.dumps(text)} === null || n.textContent.includes({json.dumps(text)}))).click()""")

    def attach(self, selector, file):
        root=self.cmd('DOM.getDocument')['root']['nodeId']
        node=self.cmd('DOM.querySelector',nodeId=root,selector=selector)['nodeId']
        self.cmd('DOM.setFileInputFiles',nodeId=node,files=[str(file)])

    def drag(self, selector):
        self.eval(f"""document.querySelector({json.dumps(selector)}).scrollIntoView({{block:'start'}})""")
        rect=self.eval(f"""document.querySelector({json.dumps(selector)}).getBoundingClientRect().toJSON()""")
        x,y=rect['x']+rect['width']*.15,rect['y']+rect['height']*.1
        x2,y2=x+rect['width']*.55,y+rect['height']*.27
        self.cmd('Input.dispatchMouseEvent',type='mousePressed',x=x,y=y,button='left',buttons=1,clickCount=1)
        self.cmd('Input.dispatchMouseEvent',type='mouseMoved',x=x2,y=y2,button='left',buttons=1)
        self.cmd('Input.dispatchMouseEvent',type='mouseReleased',x=x2,y=y2,button='left',buttons=0,clickCount=1)

@contextmanager
def browser(base, downloads):
    chrome = (os.getenv("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
              or "C:/Program Files/Google/Chrome/Application/chrome.exe")
    downloads = Path(downloads).resolve()
    downloads.mkdir(parents=True, exist_ok=True)
    tmp=tempfile.mkdtemp(prefix="writer-chrome-")
    try:
        # A disposable profile alone still lets Chrome access the macOS login keychain.
        keychain_flags = ["--use-mock-keychain", "--enable-automation"] if sys.platform == "darwin" else []
        proc=subprocess.Popen([chrome, "--headless=new", "--disable-gpu", "--remote-debugging-port=0",
            *keychain_flags,
            "--window-size=1366,900", "--no-proxy-server", "--disable-extensions", "--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost",
            "--user-data-dir="+tmp, "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            port = wait(lambda: (Path(tmp)/"DevToolsActivePort").read_text().splitlines()[0])
            endpoint = f"http://127.0.0.1:{port}/json"
            opener = build_opener(ProxyHandler({}))
            def connect(new=False):
                path = "/new?about:blank" if new else ""
                from urllib.request import Request
                req = Request(endpoint+path, method="PUT" if new else "GET")
                result = wait(lambda: json.load(opener.open(req,timeout=3)))
                address = (result if new else result[0])['webSocketDebuggerUrl']
                tab = Browser(websocket.create_connection(address,timeout=15,suppress_origin=True))
                tab.cmd("Page.bringToFront")
                tab.cmd("Emulation.setFocusEmulationEnabled",enabled=True)
                tab.new_tab = lambda: connect(True)
                return tab
            tab = connect()
            if sys.platform == "darwin":
                args = tab.cmd("Browser.getBrowserCommandLine")["arguments"]
                if "--use-mock-keychain" not in args or "--user-data-dir="+tmp not in args:
                    raise RuntimeError("Refusing to run without a mock keychain and a disposable profile")
            tab.cmd("Browser.setDownloadBehavior",behavior="allow",downloadPath=str(downloads))
            tab.cmd("Browser.grantPermissions",origin=base.rstrip("/"),permissions=["clipboardReadWrite","clipboardSanitizedWrite"])
            yield tab
            tab.socket.close()
        finally:
            proc.terminate()
            proc.wait(timeout=8)
    finally:
        time.sleep(.35)
        shutil.rmtree(tmp,ignore_errors=True)
