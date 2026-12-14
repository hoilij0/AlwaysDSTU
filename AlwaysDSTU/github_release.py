"""Publish the explicit release allowlist to hoilij0/AlwaysDSTU using existing Git credentials.

Default: read-only preflight. --publish: create draft, upload, verify hashes, publish pre-release.
No token/credential is written to a file, printed, or sent outside GitHub API hosts.
"""
import argparse
import json
import mimetypes
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from prepare_release import VERSION,sha256
from schedule_api import _tls_context

REPOSITORY="hoilij0/AlwaysDSTU"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def credentials():
    value=subprocess.run(["git","credential","fill"],input="protocol=https\nhost=github.com\npath="+REPOSITORY+".git\n\n",
        text=True,capture_output=True,env={**os.environ,"GIT_TERMINAL_PROMPT":"0","GCM_INTERACTIVE":"never"})
    parsed=dict(line.split("=",1) for line in value.stdout.splitlines() if "=" in line)
    if value.returncode or not parsed.get("password"):
        raise ValueError("Нет доступной GitHub-авторизации. Войдите в GitHub через Git Credential Manager самостоятельно.")
    return parsed["password"]


class GitHub:
    def __init__(self):
        self.token=credentials()
        self.opener=urllib.request.build_opener(NoRedirect(),urllib.request.HTTPSHandler(context=_tls_context()))

    def call(self,path,*,method="GET",payload=None,file=None):
        url=path if path.startswith("https://") else "https://api.github.com/repos/"+REPOSITORY+path
        parsed=urllib.parse.urlparse(url)
        prefix="/repos/"+REPOSITORY
        if (parsed.scheme!="https" or parsed.hostname not in ("api.github.com","uploads.github.com")
            or parsed.port not in (None,443) or parsed.username or parsed.password
            or not (parsed.path==prefix or parsed.path.startswith(prefix+"/"))):
            raise ValueError("GitHub destination is not allowlisted")
        headers={"Authorization":"Bearer "+self.token,"Accept":"application/vnd.github+json","User-Agent":"AlwaysDSTU-release"}
        if file:
            headers.update({"Content-Type":mimetypes.guess_type(file.name)[0] or "application/octet-stream","Content-Length":str(file.stat().st_size)})
            with file.open("rb") as stream:
                request=urllib.request.Request(url,data=stream,headers=headers,method=method)
                with self.opener.open(request,timeout=300) as response:
                    return json.load(response)
        raw=json.dumps(payload).encode() if payload is not None else None
        if raw is not None:
            headers["Content-Type"]="application/json"
        with self.opener.open(urllib.request.Request(url,data=raw,headers=headers,method=method),timeout=45) as response:
            return json.load(response)


def publish(api,directory,notes):
    if subprocess.check_output(["git","status","--porcelain"],text=True).strip():
        raise ValueError("Сначала нужен чистый коммит исходников и документации.")
    commit=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
    manifest=json.loads((directory/"release-manifest.json").read_text(encoding="utf-8"))
    if manifest["version"]!=VERSION or not manifest["prerelease"]:
        raise ValueError("Неверная версия набора.")
    names={f"AlwaysDSTU-{VERSION}-android-universal.apk",f"AlwaysDSTU-{VERSION}-windows-x64.exe",
           "SHA256SUMS.txt","START-HERE.txt","release-manifest.json"}
    if "android_arm64" in manifest:
        names.add(f"AlwaysDSTU-{VERSION}-android-arm64-v8a.apk")
    if {p.name for p in directory.iterdir()}!=names:
        raise ValueError("В каталоге релиза есть лишние или отсутствующие файлы.")
    sums={line.split("  ",1)[1]:line.split("  ",1)[0] for line in (directory/"SHA256SUMS.txt").read_text().splitlines()}
    for name in names:
        if name.endswith((".apk",".exe")) and sha256(directory/name)!=sums.get(name):
            raise ValueError("Контрольная сумма не совпала: "+name)
    tag="v"+VERSION
    previous=api.call("/releases?per_page=100")
    if any(item["tag_name"]==tag for item in previous):
        raise ValueError("Релиз с таким тегом уже существует; автоматическая замена запрещена.")
    release=api.call("/releases",method="POST",payload={"tag_name":tag,"target_commitish":commit,
        "name":"Always DSTU "+VERSION+" · Android и Windows","draft":True,"prerelease":True,
        "body":notes.read_text(encoding="utf-8-sig")})
    print("Created draft release:",release["id"],flush=True)
    url=release["upload_url"].split("{",1)[0]
    for name in sorted(names):
        path=directory/name
        asset=api.call(url+"?"+urllib.parse.urlencode({"name":name}),method="POST",file=path)
        if asset["size"]!=path.stat().st_size or asset.get("digest")!="sha256:"+sha256(path):
            raise ValueError("GitHub asset verification failed; release stays draft: "+name)
        print("Uploaded and verified:",name,flush=True)
    result=api.call("/releases/"+str(release["id"]),method="PATCH",payload={"draft":False,"prerelease":True,"make_latest":"false"})
    print("Published pre-release:",result["html_url"],flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish",action="store_true")
    parser.add_argument("--directory",type=Path,default=Path("dist/release-"+VERSION))
    parser.add_argument("--notes",type=Path,default=Path("RELEASE_NOTES.md"))
    args=parser.parse_args()
    try:
        api=GitHub()
        repo=api.call("")
        if repo["full_name"]!=REPOSITORY or not repo.get("permissions",{}).get("push"):
            raise ValueError("Нет права публикации в ожидаемом репозитории.")
        print("GitHub access verified:",repo["full_name"],"default branch:",repo["default_branch"],flush=True)
        if args.publish:
            publish(api,args.directory,args.notes)
    except urllib.error.HTTPError as error:
        raise SystemExit("GitHub HTTP "+str(error.code)+"; credentials were not printed. Draft (if created) is preserved.") from None
