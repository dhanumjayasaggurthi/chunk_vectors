"""Bounded source discovery for the production coordinator.

No extraction, destination writes, or object downloads during discovery.
Legacy S3 authentication is reused; legacy ingestion-log state is not.
"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path, PurePosixPath
import hashlib
import json
import re
import uuid

SUPPORTED = {".pdf", ".docx"}
_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class SourceError(Exception):
    def __init__(self, code, *, systemic=False):
        super().__init__(code)
        self.code = code
        self.systemic = systemic


def parse_s3_uri(uri):
    # S3 keys are opaque strings, not filesystem paths or HTTP URLs.
    # Do not unquote %, normalize dot segments, or drop # and ? in keys.
    if not isinstance(uri, str) or not uri.startswith("s3://") or _CONTROL.search(uri):
        raise SourceError("INVALID_S3_URI")
    bucket, sep, key = uri[5:].partition("/")
    if not sep or not _BUCKET.fullmatch(bucket) or not key or len(key.encode("utf-8")) > 1024:
        raise SourceError("INVALID_S3_URI")
    return bucket, key


def filename_format(name):
    if not isinstance(name, str) or not name or _CONTROL.search(name) or "/" in name or "\\" in name:
        raise SourceError("INVALID_FILENAME")
    suffix = PurePosixPath(name).suffix.lower()
    if suffix not in SUPPORTED:
        raise SourceError("UNSUPPORTED_FORMAT")
    return suffix[1:]


def reference_uri(path, name, mode):
    if not isinstance(path, str) or not path.strip():
        raise SourceError("EMPTY_SOURCE_PATH")
    fmt = filename_format(name)
    if mode == "uri":
        uri = path
    elif mode == "prefix":
        # Explicit prefix mode only. Bucket root is permitted.
        uri = path + ("" if path.endswith("/") else "/") + name
    elif mode == "bucket_key":
        # A single leading slash delimits the bucket, not the object key.
        # Preserve every character after the bucket separator.
        uri = "s3://" + path.removeprefix("/")
    else:
        raise ValueError("path_mode must be uri, bucket_key or prefix")
    bucket, key = parse_s3_uri(uri)
    if key.endswith("/") or PurePosixPath(key).suffix.lower() != "." + fmt:
        raise SourceError("SOURCE_EXTENSION_MISMATCH")
    return "s3://" + bucket + "/" + key


def resolve_postgres_reference(path, supplied_name, mode):
    """Return a canonical object URI and usable filename.

    Full object paths determine the format; an optional inventory filename
    is used only if it is a valid name with the matching extension.
    Prefix mode still requires a valid filename for constructing the key.
    """
    if not isinstance(path, str) or not path.strip():
        raise SourceError("EMPTY_SOURCE_PATH")
    if mode == "prefix":
        uri = reference_uri(path, supplied_name, mode)
        return uri, supplied_name, filename_format(supplied_name)
    if mode not in ("uri", "bucket_key"):
        raise ValueError("Invalid path_mode")
    uri = path if mode == "uri" else "s3://" + path.removeprefix("/")
    _, key = parse_s3_uri(uri)
    if key.endswith("/"):
        raise SourceError("SOURCE_DIRECTORY_MARKER")
    name = key.rsplit("/", 1)[-1]
    fmt = filename_format(name)
    try:
        if filename_format(supplied_name) == fmt:
            name = supplied_name
    except SourceError:
        pass
    return uri, name, fmt


def document_id(uri, fmt):
    value = hashlib.sha256(uri.encode("utf-8")).hexdigest()
    return "docx:" + value if fmt == "docx" else value


def version_metadata(obj):
    """S3 ETag is an opaque change token, not a content digest."""
    etag = obj.get("ETag")
    size = obj.get("Size", obj.get("ContentLength"))
    modified = obj.get("LastModified")
    if (not isinstance(etag, str) or not etag or type(size) is not int
            or size < 0 or modified is None):
        raise SourceError("SOURCE_VERSION_UNAVAILABLE")
    return {"etag": etag, "size": size, "last_modified": modified.isoformat(),
            "version_id": obj.get("VersionId")}


def source_settings(cfg):
    mode = cfg.get("PATHS", "source_type", fallback="nas").strip().lower()
    if mode not in ("nas", "s3", "postgres"):
        raise ValueError("PATHS.source_type must be nas, s3, or postgres")
    out = {"type": mode}
    if mode == "nas":
        return out
    s3 = cfg["S3"]
    out.update(bucket=s3.get("bucket", ""), prefix=s3.get("prefix", ""))
    if mode == "s3" and not _BUCKET.fullmatch(out["bucket"]):
        raise ValueError("S3.bucket must be configured")
    raw = s3.get("temp_dir", "").strip()
    if not raw or not Path(raw).is_absolute():
        raise ValueError("Configure an isolated absolute S3.temp_dir")
    out["temp_dir"] = str(Path(raw))
    out["temp_max_bytes"] = s3.getint("temp_max_bytes", fallback=20*1024**3)
    out["download_chunk_bytes"] = s3.getint("download_chunk_bytes", fallback=1024**2)
    # Operating limits, not document-count limits. Defaults preserve old INIs.
    for key,default,lo,hi in (
        ("download_workers",4,1,64),("connect_timeout_seconds",10,1,600),
        ("read_timeout_seconds",120,1,3600),("request_attempts",10,1,100),
        ("download_attempts",3,1,20),("download_backoff_seconds",1,1,60),
        ("admission_timeout_seconds",600,1,7200),("list_page_size",1000,1,1000)):
        value=s3.getint(key,fallback=default)
        if not lo<=value<=hi:
            raise ValueError("Invalid S3."+key)
        out[key]=value
    out["aws"]={key:s3.get(key,fallback=default) for key,default in (
        ("region","us-east-1"),("profile",""),("endpoint_url",""),
        ("access_key_id",""),("secret_access_key",""),("session_token",""))}
    out["retry_mode"]=s3.get("retry_mode","adaptive").strip()
    if out["retry_mode"] not in ("standard","adaptive","legacy"):
        raise ValueError("Invalid S3.retry_mode")
    if not (0 < out["temp_max_bytes"] and 65536 <= out["download_chunk_bytes"] <= 16*1024**2):
        raise ValueError("Invalid S3 storage/download budget")
    if mode == "postgres":
        section = cfg["POSTGRES_SOURCE"]
        target = cfg["POSTGRES"]
        inventory = {key: section.get(key, fallback) for key, fallback in (
            ("schema", ""), ("table", ""),
            ("path_column", ""), ("filename_column", ""),
            ("path_mode", "uri"), ("row_id_column", ""))}
        for key in ("schema", "table", "path_column", "filename_column", "row_id_column"):
            value = inventory[key]
            if not value and (key == "row_id_column" or
                              (key == "filename_column" and inventory["path_mode"] in ("uri", "bucket_key"))):
                continue
            if not value or "\x00" in value or len(value.encode("utf-8")) > 63:
                raise ValueError("Invalid inventory identifier: " + key)
        if inventory["path_mode"] not in ("uri", "bucket_key", "prefix"):
            raise ValueError("POSTGRES_SOURCE.path_mode must be uri, bucket_key or prefix")
        inventory["fetch_size"] = section.getint("fetch_size", fallback=1000)
        if not 1 <= inventory["fetch_size"] <= 10000:
            raise ValueError("POSTGRES_SOURCE.fetch_size must be 1..10000")
        # Explicit separate connection, otherwise a dedicated read-only
        # connection to the destination server (not a held target pool lease).
        inventory["connection"] = {
            key: section.get(key, target.get(key, default))
            for key, default in (("host", ""), ("port", "5432"),
                                 ("database", ""), ("user", ""), ("password", ""))
        }
        inventory["connection"]["connect_timeout"] = section.getint("connect_timeout_seconds", fallback=10)
        if not all(inventory["connection"][k] for k in ("host", "database", "user")):
            raise ValueError("Incomplete source database connection")
        out["inventory"] = inventory
    return out


def _invalid(path, name, error, **metadata):
    return {"path": path if isinstance(path, str) else "",
            "file_name": name if isinstance(name, str) else "",
            "source_error": error.code, **metadata}


def iter_s3(settings, client=None):
    if client is None:
        from s3_crawler import _thread_client
        client = _thread_client()
    bucket, prefix = settings["bucket"], settings["prefix"]
    # Same paginated ListObjectsV2 approach as legacy crawler. Do not
    # run its legacy DB evaluation or issue a redundant bucket probe.
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix,
                                   PaginationConfig={"PageSize":settings.get("list_page_size",1000)}):
        for obj in page.get("Contents", ()):
            key = obj["Key"]
            uri = "s3://" + bucket + "/" + key
            name = key.rsplit("/", 1)[-1]
            metadata = {"source_type": "s3", "source_relative_path": key[len(prefix):].lstrip("/")}
            try:
                if key.endswith("/") and obj.get("Size") == 0:
                    raise SourceError("SOURCE_DIRECTORY_MARKER")
                parse_s3_uri(uri)
                fmt = filename_format(name)
                version = version_metadata(obj)
                if not version["size"]:
                    raise SourceError("EMPTY_SOURCE_OBJECT")
            except SourceError as exc:
                yield _invalid(uri, name, exc, **metadata)
                continue
            yield {"path": uri, "file_name": name, "format": fmt,
                   "doc_id": document_id(uri, fmt), "source_version": version, **metadata}


def _connect_inventory(inventory):
    import psycopg2
    params = dict(inventory["connection"])
    params["dbname"] = params.pop("database")
    return psycopg2.connect(**params)


def iter_postgres(settings, connect=None):
    from psycopg2 import sql
    inv = settings["inventory"]
    info = inv["connection"]
    table = {"host": info["host"], "port": str(info["port"]),
             "database": info["database"], "schema": inv["schema"], "table": inv["table"]}
    has_name = bool(inv["filename_column"])
    cols = [inv["path_column"]] + ([inv["filename_column"]] if has_name else [])
    if inv["row_id_column"]:
        cols.append(inv["row_id_column"])
    query = sql.SQL("SELECT {} FROM {}.{}").format(
        sql.SQL(", ").join(sql.Identifier(c) for c in cols),
        sql.Identifier(inv["schema"]), sql.Identifier(inv["table"]))
    with closing((connect or _connect_inventory)(inv)) as conn:
        conn.set_session(readonly=True, autocommit=False)
        try:
            with conn.cursor(name="source_" + uuid.uuid4().hex) as cur:
                cur.itersize = inv["fetch_size"]
                cur.execute(query)
                for number, values in enumerate(cur, 1):
                    path = values[0]
                    supplied_name = values[1] if has_name else None
                    name = supplied_name if isinstance(supplied_name, str) and supplied_name else (path.rsplit("/", 1)[-1] if isinstance(path, str) else "")
                    offset = 2 if has_name else 1
                    row_id = str(values[offset]) if len(values) > offset and values[offset] is not None else None
                    metadata = {"source_type": "postgres", "source_table": table,
                                "r_object_id": name if isinstance(name, str) else None,
                                "inventory_row_id": row_id, "inventory_row_number": number}
                    # Stable reference ID; the run-local row number is not a
                    # durable identity. Identical references still each yield.
                    metadata["reference_id"] = hashlib.sha256(json.dumps(
                        [table, path, name, row_id], ensure_ascii=False,
                        sort_keys=True, default=str).encode("utf-8")).hexdigest()
                    try:
                        uri, name, fmt = resolve_postgres_reference(path, supplied_name, inv["path_mode"])
                        _, key = parse_s3_uri(uri)
                    except SourceError as exc:
                        yield _invalid(path, name, exc, **metadata)
                        continue
                    yield {"path": uri, "file_name": name, "format": fmt,
                           "doc_id": document_id(uri, fmt), "source_relative_path": key, **metadata}
        finally:
            conn.rollback()


def iter_nas(root, on_error=None):
    from retention_batch import iter_source_files
    for path in iter_source_files(root, on_error=on_error, include_unsupported=True):
        metadata = {"source_type": "nas"}
        try:
            fmt = filename_format(path.name)
        except SourceError as exc:
            yield _invalid(str(path), path.name, exc, **metadata)
            continue
        yield {"path": str(path), "file_name": path.name, "format": fmt, **metadata}


def iter_source_rows(settings, *, root=None, on_error=None, client=None):
    mode = settings["type"]
    if mode == "nas":
        yield from iter_nas(root, on_error)
    elif mode == "s3":
        yield from iter_s3(settings,client=client)
    elif mode == "postgres":
        yield from iter_postgres(settings)
    else:
        raise ValueError("Unknown source type")


def classify_s3_error(exc):
    """Never label an ambiguous 403 as a definitely missing object."""
    response = getattr(exc, "response", {}) or {}
    code = str(response.get("Error", {}).get("Code", ""))
    if code in {"NoSuchKey", "NotFound", "404", "NoSuchVersion"}:
        return SourceError("SOURCE_OBJECT_MISSING")
    if code in {"AccessDenied", "Forbidden", "403"}:
        return SourceError("SOURCE_OBJECT_ACCESS_DENIED_OR_UNDISCLOSED")
    if code in {"InvalidAccessKeyId", "ExpiredToken", "InvalidToken", "SignatureDoesNotMatch",
                "InvalidClientTokenId", "NoSuchBucket", "AuthorizationHeaderMalformed"}:
        return SourceError("SOURCE_AUTH_OR_CONFIGURATION", systemic=True)
    if type(exc).__name__ in {"NoCredentialsError", "PartialCredentialsError", "ProfileNotFound"}:
        return SourceError("SOURCE_AUTH_OR_CONFIGURATION", systemic=True)
    if code in {"PreconditionFailed", "412"}:
        return SourceError("SOURCE_VERSION_CHANGED")
    if code in {"SlowDown", "Throttling", "RequestTimeout", "InternalError", "ServiceUnavailable",
                "500", "503", "429"} or type(exc).__name__ in {
                    "ConnectTimeoutError", "ReadTimeoutError", "EndpointConnectionError",
                    "ConnectionClosedError", "IncompleteReadError", "ResponseStreamingError"}:
        return SourceError("SOURCE_TRANSIENT")
    return SourceError("SOURCE_DOWNLOAD_FAILED")


def inspect_remote(row, client):
    """Use listing metadata when present; HEAD only for inventory references."""
    if row.get("source_version") is not None:
        return row
    bucket, key = parse_s3_uri(row["path"])
    try:
        version = version_metadata(client.head_object(Bucket=bucket, Key=key))
    except SourceError:
        raise
    except Exception as exc:
        raise classify_s3_error(exc) from exc
    if version["size"] == 0:
        raise SourceError("EMPTY_SOURCE_OBJECT")
    return {**row, "source_version": version}


def reference_relation(profile):
    """Destination-only inventory provenance; one row per stable reference."""
    from reuse_materialize import identifiers
    from profile_store import _safe_identifier
    table = identifiers(profile)["table"]
    schema, name = table.rsplit(".", 1)
    # identifiers() returns already validated SQL identifiers; append only a
    # fixed suffix to the unquoted name and validate the resulting identifier.
    return schema + "." + _safe_identifier(name.strip('"') + "_source_refs")


def require_reference_store(profile):
    """Native-only qualification reuses the existing inventory reference relation without DDL."""
    from db import get_conn
    relation=reference_relation(profile)
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s)",(relation,))
            if cur.fetchone()[0] is None:
                raise ValueError("Source reference table absent; DBA must provision the existing source reference store before native-only ingestion")
    finally:
        conn.rollback()
        conn.close()


def init_reference_store(profile):
    from db import get_conn
    relation = reference_relation(profile)
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""CREATE TABLE IF NOT EXISTS {relation} (
                reference_id text PRIMARY KEY, doc_id text,
                original_filename text, canonical_source_uri text,
                source_table jsonb NOT NULL, inventory_row_id text,
                source_version jsonb, source_sha256 text,
                outcome text NOT NULL, error_code text,
                updated_at timestamptz NOT NULL DEFAULT now())""")
            cur.execute(f"""CREATE INDEX IF NOT EXISTS {'idx_' + hashlib.sha256(relation.encode()).hexdigest()[:24]} ON {relation}(doc_id)""")
        conn.commit()
    finally:
        conn.rollback()
        conn.close()


def record_reference(profile, row, final, result):
    if row.get("source_type") != "postgres" or not row.get("reference_id"):
        return
    from db import get_conn
    relation = reference_relation(profile)
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""INSERT INTO {relation} (
                reference_id,doc_id,original_filename,canonical_source_uri,
                source_table,inventory_row_id,source_version,source_sha256,
                outcome,error_code)
                VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s::jsonb,%s,%s,%s)
                ON CONFLICT (reference_id) DO UPDATE SET
                  doc_id=EXCLUDED.doc_id,original_filename=EXCLUDED.original_filename,
                  canonical_source_uri=EXCLUDED.canonical_source_uri,
                  source_table=EXCLUDED.source_table,inventory_row_id=EXCLUDED.inventory_row_id,
                  source_version=EXCLUDED.source_version,source_sha256=EXCLUDED.source_sha256,
                  outcome=EXCLUDED.outcome,error_code=EXCLUDED.error_code,updated_at=now()""",
                (row["reference_id"],row.get("doc_id"),row.get("r_object_id"),
                 row.get("path") if row.get("doc_id") else None,
                 json.dumps(row["source_table"]),row.get("inventory_row_id"),
                 json.dumps(row.get("source_version")),row.get("source_sha256"),final,
                 None if final in ("SUCCESS","SKIPPED") else
                 result.get("failure_code",result.get("error_type",result.get("status")))))
        conn.commit()
    finally:
        conn.rollback()
        conn.close()
