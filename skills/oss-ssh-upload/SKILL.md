---
name: oss-ssh-upload
description: Upload files or a directory from an SSH-accessible server directly to Alibaba Cloud OSS using short-lived multipart PUT URLs signed with local ossutil credentials. Use when the source server has Python but cannot use ossutil or when the payload should travel from the server to OSS.
---

# Upload from SSH to Alibaba Cloud OSS

Use [scripts/upload.py](scripts/upload.py) on the controller where ossutil 2.x is configured. The controller needs OpenSSH and Python 3.9+. The source server needs SSH access, Python 3.9+, and direct HTTPS access to OSS. The SSH client uses its configured host-key policy. The source receives only pre-signed upload URLs and the Python worker over SSH stdin.

Run the bundled script with the source and destination supplied by the user.

```bash
state_dir="$(mktemp -d)"
python3 /path/to/oss-ssh-upload/scripts/upload.py \
  --ssh-target example-user@source.example.org \
  --source /absolute/path/to/export \
  --oss oss://example-bucket/team/export/ \
  --state "$state_dir/transfer.json"
```

- SSH aliases inherit the user's OpenSSH configuration. Pass the connection details with `--port`, `--identity-file`, or repeated `--ssh-option KEY=VALUE` when needed. Use `--remote-python` if the interpreter has a different name or path.
- The source can be a regular file or a directory. A directory's relative file paths are appended to the OSS prefix. A file uses its basename. The uploader rejects symlinks and special files. OSS represents files as objects and empty directories have no objects.
- The signer reads the local AK or STS tuple from the ossutil config file. Choose other credentials with `--config-file` and `--profile`. Set `--region` if the destination bucket's region differs from the profile. Use `--control-endpoint` for a custom endpoint on the controller. For an assumed identity, use a local profile containing its resolved STS credentials.
- The source probes the bucket's regional internal endpoint first and falls back to its public endpoint. Use `--route internal` or `--route public` to select one explicitly. The default link lifetime is 7,200 seconds and can be set with `--expires SECONDS`.
- The controller checks for destination collisions before initiating uploads. Use an inactive destination prefix when other writers can modify the same keys, especially on versioned buckets. The source streams each part over HTTPS and validates the part's MD5 against OSS. The controller commits the ordered parts and verifies each object's size and combined CRC64. For a zero-byte file the controller creates the empty object directly.

After a network interruption, rerun the same command with the same state path. It signs pending parts again and checks already committed objects against the recorded checksums. Keep the state path available until every object is verified. The state records source attributes, upload IDs, and part results. Treat the state as local transfer metadata and keep signed URLs out of logs and chat.

Report the destination, transferred files, and verification result. On failure, retain the state and report the specific failed step.
