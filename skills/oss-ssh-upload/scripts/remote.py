"""Executed from SSH stdin on the source server. Requires Python 3.9+."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import md5
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
import stat
import time
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET


class TransferError(Exception):
    pass


def emit(event, *values):
    print("OSS_SSH_UPLOAD " + json.dumps([event, *values]), flush=True)


def fingerprint(info):
    if not stat.S_ISREG(info.st_mode):
        raise TransferError("Source includes a symlink or a special file")
    return [info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_dev, info.st_ino]


def inventory(source):
    if not source.is_dir() or source.is_symlink():
        return {source.name: fingerprint(source.lstat())}

    def scan_error(error):
        raise error

    files = {}
    for directory, folders, names in os.walk(source, onerror=scan_error):
        for name in folders:
            entry = Path(directory) / name
            if not stat.S_ISDIR(entry.lstat().st_mode):
                raise TransferError(f"Source includes a directory symlink at {entry.relative_to(source)!s}")
        for name in names:
            entry = Path(directory) / name
            files[entry.relative_to(source).as_posix()] = fingerprint(entry.lstat())
    return files


def probe(host):
    conn = HTTPSConnection(host, timeout=6)
    try:
        conn.request("HEAD", "/")
        response = conn.getresponse()
        return response.getheader("x-oss-request-id") is not None
    except (OSError, HTTPException):
        return False
    finally:
        conn.close()


class PartReader:
    def __init__(self, stream, length):
        self.stream = stream
        self.remaining = length
        self.digest = md5(usedforsecurity=False)

    def read(self, size):
        if self.remaining == 0:
            return b""
        data = self.stream.read(min(size, self.remaining))
        if not data:
            raise TransferError("The source ended before the part was read")
        self.remaining -= len(data)
        self.digest.update(data)
        return data


def put_part(path, snapshot, host, offset, length, url):
    endpoint = urlsplit(url)
    if endpoint.scheme != "https" or endpoint.netloc != host or not endpoint.query:
        raise TransferError("Unexpected signed HTTPS endpoint")

    for attempt in range(4):
        conn = HTTPSConnection(host, timeout=45, blocksize=1024 * 1024)
        try:
            with path.open("rb") as stream:
                if fingerprint(os.fstat(stream.fileno())) != snapshot:
                    raise TransferError("The source changed before upload")
                stream.seek(offset)
                body = PartReader(stream, length)
                conn.request("PUT", endpoint.path + "?" + endpoint.query, body,
                             {"Content-Length": str(length)})
                response = conn.getresponse()
                payload = response.read(65536)
                if response.status == 200:
                    etag = response.getheader("ETag", "")
                    crc = response.getheader("x-oss-hash-crc64ecma", "")
                    if fingerprint(os.fstat(stream.fileno())) != snapshot:
                        raise TransferError("The source changed during upload")
                    if body.remaining == 0 and etag.lower() == f'"{body.digest.hexdigest()}"' and crc.isdecimal():
                        return etag, int(crc)
                    reason = "OSS part checksum differs from the streamed part"
                else:
                    try:
                        code = ET.fromstring(payload).findtext("Code") or ""
                    except ET.ParseError:
                        code = ""
                    safe_code = code if re.fullmatch(r"[A-Za-z0-9_]{1,80}", code) else ""
                    reason = f"OSS HTTP {response.status} {safe_code}".strip()
                    if response.status not in (408, 429) and response.status < 500:
                        raise TransferError(reason)
        except (OSError, HTTPException) as error:
            reason = type(error).__name__
        finally:
            conn.close()
        if attempt < 3:
            time.sleep(2 ** attempt)
    raise TransferError(reason)


def main(plan):
    source = Path(plan["source"])
    if plan["action"] == "inventory":
        emit("inventory", inventory(source))
        if plan["endpoints"]:
            host = next((host for host in plan["endpoints"] if probe(host)), None)
            if host is None:
                raise TransferError("The source server could not reach an OSS endpoint over HTTPS")
            emit("endpoint", host)
        return

    name = plan["name"]
    path = source / name if source.is_dir() else source
    snapshot = plan["snapshot"]
    if fingerprint(path.lstat()) != snapshot:
        raise TransferError("The source changed after the directory was inventoried")
    jobs = plan["parts"]
    with ThreadPoolExecutor(max_workers=plan["workers"]) as pool:
        pending = {
            pool.submit(put_part, path, snapshot, plan["host"], offset, length, url): number
            for number, offset, length, url in jobs
        }
        try:
            for future in as_completed(pending):
                number = pending[future]
                try:
                    etag, crc = future.result()
                except TransferError as error:
                    raise TransferError(f"{name!r} part {number}: {error}") from None
                emit("part", number, etag, crc)
        finally:
            for future in pending:
                future.cancel()


try:
    main(plan)
except TransferError as error:
    emit("error", str(error))
    raise SystemExit(1)
except (OSError, ValueError) as error:
    emit("error", f"Source server reported {type(error).__name__}")
    raise SystemExit(1)
