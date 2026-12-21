#!/usr/bin/env python3
"""Sign on the controller, upload from the SSH source, and commit on OSS."""

import argparse
import configparser
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import hmac
import json
import mimetypes
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import sys
import tempfile
from urllib.parse import quote

MIB = 1024 ** 2
MAX_PARTS = 10000
WORKER = Path(__file__).with_name("remote.py")
BOOTSTRAP = (
    "import json,sys; plan=json.load(sys.stdin); "
    "exec(compile(plan.pop('code'), '<oss-source>', 'exec'), {'plan':plan})"
)
EVENT_PREFIX = "OSS_SSH_UPLOAD "


class TransferError(Exception):
    pass


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ssh-target", required=True, help="SSH alias or user@host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--identity-file", type=Path)
    parser.add_argument("--ssh-option", action="append", default=[], metavar="KEY=VALUE")
    parser.add_argument("--remote-python", default="python3")
    parser.add_argument("--source", required=True, help="Absolute source server path")
    parser.add_argument("--oss", required=True, help="oss://bucket/prefix/ (source names are appended)")
    parser.add_argument("--state", required=True, type=Path, help="Local resume-state JSON path")
    parser.add_argument("--config-file", type=Path, default=Path.home() / ".ossutilconfig")
    parser.add_argument("--profile", default="default")
    parser.add_argument("--region", help="Bucket region when different from the configured region")
    parser.add_argument("--control-endpoint", help="OSS API endpoint used by the local ossutil")
    parser.add_argument("--route", choices=("auto", "internal", "public"), default="auto")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--part-mib", type=int, default=64)
    parser.add_argument("--expires", type=int, default=7200, metavar="SECONDS")
    args = parser.parse_args()
    if not args.source.startswith("/") or args.ssh_target.startswith("-"):
        parser.error("Supply an absolute server source path and a valid SSH destination")
    if not args.oss.startswith("oss://"):
        parser.error("--oss must use oss://bucket/prefix/")
    if not (1 <= args.part_mib <= 5120 and 1 <= args.workers <= 32 and 60 <= args.expires <= 604800):
        parser.error("Use 1–5120 MiB per part, 1–32 workers, and 60–604800 seconds for links")
    return args


class OSS:
    def __init__(self, args):
        config = configparser.ConfigParser(interpolation=None)
        config.read(args.config_file.expanduser())
        profile = next((name for name in (args.profile, f"profile {args.profile}") if name in config), None)
        if not profile:
            raise TransferError("The named ossutil credential profile is missing")
        self.credentials = config[profile]
        self.region = args.region or self.credentials.get("region")
        if not self.region or not re.fullmatch(r"[a-z0-9-]+", self.region):
            raise TransferError("Specify the OSS bucket region with --region")
        if not all(self.credentials.get(field) for field in ("accesskeyid", "accesskeysecret")):
            raise TransferError("Use an ossutil profile with an AccessKey pair or an STS credential tuple")
        mode = self.credentials.get("mode", "").lower()
        if mode not in ("", "ak", "ststoken") or self.credentials.get("rolearn"):
            raise TransferError("Use a profile containing the resolved AK or STS credentials")
        self.bucket, _, prefix = args.oss[6:].partition("/")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", self.bucket):
            raise TransferError("The OSS bucket name is invalid")
        self.prefix = prefix.rstrip("/")
        if self.prefix:
            self.prefix += "/"
        self.flags = [
            "--config-file", str(args.config_file.expanduser()),
            "--ignore-env-var", "--region", self.region, "--sign-version", "v4",
            "--output-format", "json", "--retry-times", "1",
            "--connect-timeout", "10", "--read-timeout", "60",
        ]
        if args.profile != "default":
            self.flags += ["--profile", args.profile]
        control_endpoint = args.control_endpoint
        if control_endpoint is None and self.region != self.credentials.get("region"):
            control_endpoint = f"https://oss-{self.region}.aliyuncs.com"
        if control_endpoint:
            self.flags += ["--endpoint", control_endpoint]
        self.expires = args.expires

    def endpoints(self, route):
        internal = f"{self.bucket}.oss-{self.region}-internal.aliyuncs.com"
        public = f"{self.bucket}.oss-{self.region}.aliyuncs.com"
        return {"auto": [internal, public], "internal": [internal], "public": [public]}[route]

    def api(self, operation, name, *flags, missing_ok=False):
        key = self.prefix + name
        result = subprocess.run(
            ["ossutil", "api", operation, "--bucket", self.bucket, "--key", key,
             *flags, *self.flags], capture_output=True, text=True, timeout=150,
        )
        if result.returncode:
            output = result.stdout + result.stderr
            if missing_ok and re.search(r"NoSuchKey|status\s*code\s*[:=]?\s*404", output, re.I):
                return None
            codes = re.findall(
                r"\b(?:AccessDenied|NoSuchUpload|FileAlreadyExists|InvalidPart|InvalidArgument|"
                r"SignatureDoesNotMatch|SecurityTokenExpired|RequestTimeout|NoSuchBucket)\b", output,
            )
            hint = f" ({codes[0]})" if codes else ""
            raise TransferError(f"ossutil {operation} failed for {key!r}{hint}")
        response = result.stdout.lstrip()
        return json.JSONDecoder().raw_decode(response)[0] if response.startswith("{") else {}

    def head(self, name):
        result = self.api("head-object", name, missing_ok=True)
        if result is None:
            return None
        return {key.lower(): values[0] for key, values in result["Header"].items() if values}

    def presign(self, name, host, upload_id, number):
        now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        date = now[:8]
        scope = f"{date}/{self.region}/oss/aliyun_v4_request"
        query = {
            "partNumber": str(number), "uploadId": upload_id,
            "x-oss-additional-headers": "host",
            "x-oss-credential": f"{self.credentials['accesskeyid']}/{scope}",
            "x-oss-date": now, "x-oss-expires": str(self.expires),
            "x-oss-signature-version": "OSS4-HMAC-SHA256",
        }
        if self.credentials.get("ststoken"):
            query["x-oss-security-token"] = self.credentials["ststoken"]
        escaped = sorted((quote(key, safe=""), quote(value, safe="")) for key, value in query.items())
        canonical_query = "&".join(f"{key}={value}" for key, value in escaped)
        path = quote("/" + self.prefix + name, safe="/")
        canonical = "\n".join(("PUT", "/" + self.bucket + path, canonical_query,
                               f"host:{host}\n", "host", "UNSIGNED-PAYLOAD"))
        message = "\n".join(("OSS4-HMAC-SHA256", now, scope, sha256(canonical.encode()).hexdigest()))
        signing_key = ("aliyun_v4" + self.credentials["accesskeysecret"]).encode()
        for part in (date, self.region, "oss", "aliyun_v4_request"):
            signing_key = hmac.digest(signing_key, part.encode(), "sha256")
        signature = hmac.digest(signing_key, message.encode(), "sha256").hex()
        return f"https://{host}{path}?{canonical_query}&x-oss-signature={signature}"


def ssh_events(args, action, **fields):
    command = [
        "ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
    ]
    if args.port is not None:
        command += ["-p", str(args.port)]
    if args.identity_file is not None:
        command += ["-i", str(args.identity_file.expanduser()), "-o", "IdentitiesOnly=yes"]
    for option in args.ssh_option:
        command += ["-o", option]
    command += [args.ssh_target, shlex.join([args.remote_python, "-c", BOOTSTRAP])]
    plan = {"code": WORKER.read_text(), "source": args.source, "action": action, **fields}
    # Prevent an SSH SendEnv wildcard from forwarding OSS credentials.
    env = {key: value for key, value in os.environ.items() if not key.startswith("OSS_")}
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, env=env) as process:
        try:
            process.stdin.write(json.dumps(plan))
            process.stdin.close()
            for line in process.stdout:
                if line.startswith(EVENT_PREFIX):
                    event, *values = json.loads(line[len(EVENT_PREFIX):])
                    if event == "error":
                        raise TransferError(values[0])
                    yield event, values
            if process.wait():
                raise TransferError("SSH or the source Python worker exited early")
        finally:
            if process.poll() is None:
                process.terminate()


def snapshot(args, endpoints):
    events = dict(ssh_events(args, "inventory", endpoints=endpoints))
    if "inventory" not in events or (endpoints and "endpoint" not in events):
        raise TransferError("The SSH source did not return its inventory or upload endpoint")
    files = events["inventory"][0]
    for name in files:
        if PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts:
            raise TransferError("The source returned an invalid relative file name")
    return files, events.get("endpoint", [None])[0]


def crc_product(matrix, value):
    result = 0
    while value:
        bit = value & -value
        result ^= matrix[bit.bit_length() - 1]
        value ^= bit
    return result


def crc_square(matrix):
    return [crc_product(matrix, value) for value in matrix]


def combine_crc(left, right, right_length):
    # OSS uses the reflected CRC-64/ECMA polynomial. Advance by right_length bytes.
    if left == 0 or right_length == 0:
        return right if right_length else left
    one_bit = [0xC96C5795D7870F42] + [1 << index for index in range(63)]
    operator = crc_square(crc_square(crc_square(one_bit)))
    while right_length:
        if right_length & 1:
            left = crc_product(operator, left)
        right_length >>= 1
        if right_length:
            operator = crc_square(operator)
    return left ^ right


def part_ranges(size, target_mib):
    minimum = (size + MAX_PARTS * MIB - 1) // (MAX_PARTS * MIB)
    chunk = max(target_mib, minimum) * MIB
    if chunk > 5120 * MIB:
        raise TransferError("A source file exceeds the OSS multipart size limit")
    return {str(index): (offset, min(chunk, size - offset))
            for index, offset in enumerate(range(0, size, chunk), 1)}


def persist(path, state):
    draft = path.with_suffix(path.suffix + ".new")
    with draft.open("w") as stream:
        json.dump(state, stream, ensure_ascii=True, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    draft.replace(path)


def expected_parts(parts, ranges):
    checksum = 0
    manifest = []
    for number, (_, length) in ranges.items():
        etag, part_crc = parts[number]
        manifest.append({"PartNumber": number, "ETag": etag})
        checksum = combine_crc(checksum, part_crc, length)
    return checksum, manifest


def verify(name, metadata, size, checksum):
    if not metadata or metadata.get("content-length") != str(size):
        raise TransferError(f"OSS size verification failed for {name!r}")
    actual_crc = metadata.get("x-oss-hash-crc64ecma")
    if size == 0 and actual_crc is None and metadata.get("etag", "").lower() == '"d41d8cd98f00b204e9800998ecf8427e"':
        return
    if actual_crc != str(checksum):
        raise TransferError(f"OSS CRC64 verification failed for {name!r}")


def transfer_object(args, oss, name, info, host, ranges, state):
    jobs = state["objects"]
    content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    size = info[0]
    if name not in jobs:
        upload_id = None
        if size:
            result = oss.api("initiate-multipart-upload", name, "--forbid-overwrite", "true",
                             "--content-type", content_type)
            if result.get("Key") != oss.prefix + name or not result.get("UploadId"):
                raise TransferError(f"OSS did not return a multipart upload ID for {name!r}")
            upload_id = result["UploadId"]
        jobs[name] = {"upload_id": upload_id, "parts": {}}
        persist(args.state, state)

    job = jobs[name]
    completed = job["parts"]
    pending = [(number, offset, length) for number, (offset, length) in ranges.items() if number not in completed]
    if pending:
        print(f"Uploading {name!r} over HTTPS ({len(completed)}/{len(ranges)} parts confirmed)", flush=True)
    for start in range(0, len(pending), 64):
        plan = [
            (number, offset, length, oss.presign(name, host, job["upload_id"], number))
            for number, offset, length in pending[start:start + 64]
        ]
        for event, values in ssh_events(args, "upload", name=name, snapshot=info, host=host,
                                        workers=args.workers, parts=plan):
            if event != "part":
                raise TransferError("The source returned an unexpected upload event")
            number, etag, crc = values
            if number not in ranges or number in completed:
                raise TransferError("The source returned an unexpected part number")
            completed[number] = [etag, crc]
            persist(args.state, state)
            print(f"Confirmed {name!r} part {number} ({len(completed)}/{len(ranges)})", flush=True)

    if set(completed) != set(ranges):
        raise TransferError(f"The part list for {name!r} is incomplete")
    checksum, parts = expected_parts(completed, ranges)
    if size:
        with tempfile.TemporaryDirectory(prefix="oss-parts-") as directory:
            manifest = Path(directory) / "parts.json"
            manifest.write_text(json.dumps({"Part": parts}))
            oss.api("complete-multipart-upload", name, "--upload-id", job["upload_id"],
                    "--forbid-overwrite", "true", "--complete-multipart-upload", f"file://{manifest}")
    else:
        oss.api("put-object", name, "--forbid-overwrite", "--content-type", content_type,
                "--body", "file:///dev/null")
    verify(name, oss.head(name), size, checksum)
    print(f"Verified {name!r}: {size} bytes, CRC64 {checksum}", flush=True)


def run(args):
    oss = OSS(args)
    files, _ = snapshot(args, [])
    if not files:
        raise TransferError("No regular files were found in the source")
    ranges = {name: part_ranges(info[0], args.part_mib) for name, info in files.items()}
    if any(len((oss.prefix + name).encode("utf-8")) > 1023 for name in files):
        raise TransferError("A destination OSS key exceeds 1023 UTF-8 bytes")
    task = {
        "ssh_target": args.ssh_target, "port": args.port, "source": args.source.rstrip("/") or "/",
        "oss": f"oss://{oss.bucket}/{oss.prefix}", "region": oss.region,
        "part_mib": args.part_mib, "files": files,
    }
    state = {"version": 1, "task": task, "objects": {}}
    if args.state.exists():
        state = json.loads(args.state.read_text())
        if state.get("version") != 1 or state.get("task") != task:
            raise TransferError("Resume state does not match this source snapshot or destination")
    print(f"Source has {len(files)} file(s), {sum(info[0] for info in files.values())} bytes", flush=True)

    remaining = []
    for name, info in files.items():
        metadata = oss.head(name)
        if metadata is None:
            remaining.append(name)
            continue
        prior = state["objects"].get(name)
        if prior is None or set(prior["parts"]) != set(ranges[name]):
            raise TransferError(f"Destination object already exists: {oss.prefix + name!r}")
        checksum, _ = expected_parts(prior["parts"], ranges[name])
        verify(name, metadata, info[0], checksum)
        print(f"Verified existing {name!r}: {info[0]} bytes, CRC64 {checksum}", flush=True)

    host = None
    if any(files[name][0] for name in remaining):
        current, host = snapshot(args, oss.endpoints(args.route))
        if current != files:
            raise TransferError("The source changed during preflight")
        print(f"Source HTTPS endpoint: {host}", flush=True)
    for name in sorted(remaining, key=lambda entry: files[entry][0]):
        transfer_object(args, oss, name, files[name], host, ranges[name], state)
    current, _ = snapshot(args, [])
    if current != files:
        raise TransferError("The source inventory changed during the transfer")
    print(f"All {len(files)} object(s) verified at oss://{oss.bucket}/{oss.prefix}", flush=True)


def main():
    args = arguments()
    os.umask(0o077)
    args.state = args.state.expanduser().absolute()
    try:
        with args.state.with_suffix(args.state.suffix + ".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise TransferError("Another process is using this transfer state") from None
            run(args)
    except TransferError as error:
        print(f"Upload stopped: {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(f"Upload stopped: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
