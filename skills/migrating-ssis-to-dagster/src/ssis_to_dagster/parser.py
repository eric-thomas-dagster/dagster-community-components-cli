"""Read SSIS packages and projects.

Inputs (any mix in one folder, or a single file):
- `*.dtsx` packages, PackageFormatVersion 6 (SQL Server 2012) and 8 (2014 and later). Format 3 (2008) and older is reported, not read.
- `*.ispac` (a zip of the packages, `*.conmgr`, `Project.params` and `@Project.manifest`), `*.dtproj` (its embedded manifest says which packages
  are entry points and holds the `CM.*` connection parameters), `Project.params`, `*.conmgr`.
- `*.sql`: an SSISDB environment script (`catalog.create_environment`, `create_environment_variable`, `set_object_parameter_value` with
  `@value_type = 'R'`), the only form environments take outside the catalog.

Secrets never leave this module: passwords in connection strings, Sensitive parameters and encrypted properties are dropped and counted.
"""
from __future__ import annotations

import io
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from .model import (Column, Component, ConnMgr, Constraint, DataFlow, Environment, EnvVariable, Executable, Package, Param, Port, Project,
                    Variable)

DTS = "www.microsoft.com/SqlServer/Dts"
SSIS = "www.microsoft.com/SqlServer/SSIS"
SQLTASK = "www.microsoft.com/sqlserver/dts/tasks/sqltask"
MAIL = "www.microsoft.com/sqlserver/dts/tasks/sendmailtask"


def d(name: str) -> str:
    return f"{{{DTS}}}{name}"


def s(name: str) -> str:
    return f"{{{SSIS}}}{name}"


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def attr(el, name: str, default: str = "") -> str:
    """A DTS:-namespaced attribute, or the plain one (task data elements mix both)."""
    if el is None:
        return default
    v = el.get(d(name))
    if v is None:
        v = el.get(name)
    if v is None:
        for k, val in el.attrib.items():
            if local(k) == name:
                return val
        return default
    return v


def xml_unescape(v: str) -> str:
    """SSIS writes special characters in names and delimiters as `_xHHHH_`."""
    return re.sub(r"_x([0-9A-Fa-f]{4})_", lambda m: chr(int(m.group(1), 16)), v or "")


_SECRET_KEYS = ("password", "pwd", "accountkey", "sharedaccesssignature", "clientsecret")


def strip_secrets(conn_str: str) -> tuple[str, list[str]]:
    parts, dropped = [], []
    for p in (conn_str or "").split(";"):
        k = p.split("=", 1)[0].strip().lower().replace(" ", "")
        if k in _SECRET_KEYS:
            dropped.append(p.split("=", 1)[0].strip())
            continue
        parts.append(p)
    return ";".join(parts), dropped


def conn_props(conn_str: str) -> dict:
    out = {}
    for p in (conn_str or "").split(";"):
        if "=" in p:
            k, v = p.split("=", 1)
            out[k.strip().lower()] = v.strip().strip('"')
    return out


# ---------------------------------------------------------------- types

def coerce(dtype: int, text):
    """A variable or parameter value from its DTS:DataType code (SPEC 2.8.1.1)."""
    if text is None:
        return None
    t = str(text)
    try:
        if dtype in (2, 3, 16, 17, 18, 19, 20, 21, 22, 23):
            return int(t) if t.strip() else 0
        if dtype in (4, 5):
            return float(t) if t.strip() else 0.0
        if dtype in (6, 14, 131):
            from decimal import Decimal
            return Decimal(t) if t.strip() else Decimal(0)
        if dtype == 11:
            return t.strip().lower() in ("true", "1", "-1")
        if dtype == 7:
            from datetime import datetime
            for fmt in ("%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
                try:
                    return datetime.strptime(t.strip(), fmt)
                except ValueError:
                    pass
            return t
        if dtype == 13:
            return None
    except (ValueError, ArithmeticError):
        return t
    return t


# Project parameter DataType follows System.TypeCode (observed 18 String, 3 Boolean): map it to the DTS codes used everywhere else.
_TYPECODE = {3: 11, 5: 16, 6: 17, 7: 2, 8: 18, 9: 3, 10: 19, 11: 20, 12: 21, 13: 4, 14: 5, 15: 14, 16: 7, 18: 8}


# ---------------------------------------------------------------- connection managers

def read_conn(el, scope: str) -> ConnMgr:
    name = xml_unescape(attr(el, "ObjectName"))
    cn = attr(el, "CreationName")
    kind, _, provider = cn.partition(":")
    c = ConnMgr(id=attr(el, "DTSID"), name=name, kind=kind.upper() if kind else "", provider=provider, scope=scope)
    for pe in el.findall(d("PropertyExpression")):
        c.expressions[attr(pe, "Name")] = pe.text or ""
    od = el.find(d("ObjectData"))
    inner = None
    if od is not None:
        inner = od.find(d("ConnectionManager"))
        if inner is None and len(od):
            inner = od[0]
    raw = attr(inner, "ConnectionString")
    c.conn_str, c.secrets = strip_secrets(raw)
    if c.kind == "OLEDB":
        c.provider = conn_props(raw).get("provider", "")
    if inner is not None:
        for k in ("Format", "Unicode", "CodePage", "ColumnNamesInFirstDataRow", "HeaderRowsToSkip", "HeaderRowDelimiter", "RowDelimiter",
                  "TextQualifier", "DataRowsToSkip", "FileUsageType", "LocaleID"):
            v = attr(inner, k, None)
            if v is not None:
                c.props[k] = xml_unescape(v)
        cols = []
        for fc in inner.iter(d("FlatFileColumn")):
            cols.append({"name": xml_unescape(attr(fc, "ObjectName")), "delimiter": xml_unescape(attr(fc, "ColumnDelimiter")),
                         "dtype": int(attr(fc, "DataType", "129") or 129), "width": int(attr(fc, "MaximumWidth", "0") or 0),
                         "precision": int(attr(fc, "DataPrecision", "0") or 0), "scale": int(attr(fc, "DataScale", "0") or 0),
                         "qualified": attr(fc, "TextQualified", "True") == "True", "type": attr(fc, "ColumnType", "Delimited"),
                         "column_width": int(attr(fc, "ColumnWidth", "0") or 0)})
        if cols:
            c.props["columns"] = cols
        ftp = inner.find(d("FtpConnection"))
        if ftp is not None:
            c.props.update({"server": attr(ftp, "ServerName"), "port": attr(ftp, "ServerPort", "21"), "user": attr(ftp, "ServerUserName"),
                            "passive": attr(ftp, "UsePassiveMode", "False")})
            if any(attr(p, "Name") == "ServerPassword" for p in ftp.findall(d("Property"))):
                c.secrets.append("ServerPassword")
        for p in inner.iter(d("Property")):
            if p.get("Sensitive") == "1" or p.get("Encrypted") == "1":
                if attr(p, "Name") not in c.secrets:
                    c.secrets.append(attr(p, "Name"))
    return c


# ---------------------------------------------------------------- variables / parameters

def read_variables(parent) -> list[Variable]:
    out = []
    vs = parent.find(d("Variables"))
    for v in (vs if vs is not None else []):
        if local(v.tag) != "Variable":
            continue
        val = v.find(d("VariableValue"))
        dt = int(attr(val, "DataType", "8") or 8)
        expr = attr(v, "Expression") if attr(v, "EvaluateAsExpression") == "True" else None
        out.append(Variable(ns=attr(v, "Namespace", "User"), name=attr(v, "ObjectName"), dtype=dt,
                            value=coerce(dt, val.text if val is not None else None), expression=expr,
                            read_only=attr(v, "ReadOnly") == "True", id=attr(v, "DTSID")))
    return out


def read_package_params(root) -> list[Param]:
    out = []
    pp = root.find(d("PackageParameters"))
    for p in (pp if pp is not None else []):
        dt = int(attr(p, "DataType", "8") or 8)
        sens = attr(p, "Sensitive") == "True"
        val = None
        for prop in p.findall(d("Property")):
            if attr(prop, "Name") == "ParameterValue" and not sens and prop.get("Sensitive") != "1":
                val = coerce(dt, prop.text)
        out.append(Param(name=attr(p, "ObjectName"), scope="Package", dtype=dt, value=val, sensitive=sens, required=attr(p, "Required") == "True"))
    return out


def read_project_params(xml_text: str) -> list[Param]:
    out = []
    if not xml_text.strip():
        return out
    root = ET.fromstring(xml_text)
    for p in root.iter(s("Parameter")):
        props = {attr(pr, "Name"): (pr.text or "") for pr in p.iter(s("Property"))}
        dt = _TYPECODE.get(int(props.get("DataType") or 18), 8)
        sens = props.get("Sensitive") == "1"
        out.append(Param(name=attr(p, "Name"), scope="Project", dtype=dt, value=None if sens else coerce(dt, props.get("Value")),
                         sensitive=sens, required=props.get("Required") == "1"))
    return out


# ---------------------------------------------------------------- control flow

def exe_kind(cn: str) -> str:
    c = cn or ""
    u = c.upper()
    if u.startswith("STOCK:SEQUENCE"):
        return "Sequence"
    if u.startswith("STOCK:FORLOOP"):
        return "ForLoop"
    if u.startswith("STOCK:FOREACHLOOP"):
        return "ForEach"
    for key, kind in (("PIPELINE", "DataFlow"), ("EXECUTESQLTASK", "ExecuteSQL"), ("SQLTASK", "ExecuteSQL"), ("EXECUTEPACKAGETASK", "ExecutePackage"),
                      ("SCRIPTTASK", "Script"), ("FILESYSTEMTASK", "FileSystem"), ("FTPTASK", "Ftp"), ("SENDMAILTASK", "SendMail"),
                      ("EXPRESSIONTASK", "Expression"), ("EXECUTEPROCESS", "ExecuteProcess"), ("BULKINSERTTASK", "BulkInsert"),
                      ("DATAPROFILINGTASK", "DataProfiling"), ("WEBSERVICETASK", "WebService"), ("XMLTASK", "Xml"), ("TRANSFER", "Transfer"),
                      ("CDC", "Cdc"), ("PACKAGE", "Package")):
        if key in u.replace(".", "").replace(" ", "") or key in u:
            return kind
    return "Other"


def _task_data(e: Executable, od) -> None:
    if od is None or not len(od):
        return
    el = od[0]
    tag = local(el.tag)
    if e.kind == "ExecuteSQL":
        e.props.update({k: attr(el, k) for k in ("Connection", "SqlStatementSource", "SqlStmtSourceType", "ResultType", "IsStoredProc",
                                                  "TimeOut", "BypassPrepare", "CodePage") if attr(el, k, None) is not None})
        e.props["results"] = [(attr(b, "ResultName"), attr(b, "DtsVariableName")) for b in el.findall(f"{{{SQLTASK}}}ResultBinding")]
        e.props["params"] = [{"name": attr(b, "ParameterName"), "variable": attr(b, "DtsVariableName"),
                              "direction": attr(b, "ParameterDirection", "Input"), "dtype": attr(b, "DataType"), "size": attr(b, "ParameterSize")}
                             for b in el.findall(f"{{{SQLTASK}}}ParameterBinding")]
    elif e.kind == "DataFlow" and tag == "pipeline":
        e.dataflow = read_dataflow(el)
    elif e.kind == "ExecutePackage":
        for ch in el:
            if local(ch.tag) == "ParameterAssignment":
                e.props.setdefault("assignments", []).append(
                    {local(x.tag): (x.text or "") for x in ch})
            else:
                e.props[local(ch.tag)] = ch.text or ""
        for k, v in el.attrib.items():
            e.props[local(k)] = v
    elif e.kind == "Script":
        e.props.update({k: el.get(k, "") for k in ("Language", "ReadOnlyVariables", "ReadWriteVariables", "EntryPoint", "Name")})
        for item in el.iter():
            n = item.get("Name", "")
            if local(item.tag) == "ProjectItem" and re.search(r"ScriptMain\.(cs|vb)$", n, re.I):
                e.props["source"] = item.text or ""
                e.props["source_name"] = n
    elif e.kind == "SendMail":
        e.props.update({local(k): v for k, v in el.attrib.items()})
        att = [a.text or attr(a, "Path") for a in el.iter() if local(a.tag) == "Attachments"]
        if att:
            e.props["Attachments"] = att
    elif e.kind == "Expression":
        e.props["Expression"] = attr(el, "Expression")
    else:
        e.props.update({local(k): v for k, v in el.attrib.items()})
        e.props["_element"] = tag


def _foreach(e: Executable, el) -> None:
    en = el.find(d("ForEachEnumerator"))
    if en is not None:
        e.props["enumerator"] = attr(en, "CreationName").split(",")[0]
        ep = {}
        for pe in en.findall(d("PropertyExpression")):
            ep[attr(pe, "Name")] = pe.text or ""
        e.props["enumerator_expressions"] = ep
        od = en.find(d("ObjectData"))
        props, items = {}, []
        for x in (od.iter() if od is not None else []):
            for k, v in x.attrib.items():
                if local(x.tag) == "FEIEItemValue":
                    continue
                props[local(k)] = v
            if local(x.tag) == "FEIEItem":
                items.append([{"type": int(iv.get("Type", "8")), "value": iv.get("Value", "")} for iv in x if local(iv.tag) == "FEIEItemValue"])
        e.props["enum"] = props
        if items:
            e.props["items"] = items
    maps = el.find(d("ForEachVariableMappings"))
    e.props["mappings"] = [(int(attr(m, "ValueIndex", "0") or 0), attr(m, "VariableName")) for m in (maps if maps is not None else [])]


def read_executable(el, kind: str | None = None) -> Executable:
    cn = attr(el, "CreationName") or attr(el, "ExecutableType")
    e = Executable(ref=attr(el, "refId") or attr(el, "ObjectName"), name=xml_unescape(attr(el, "ObjectName")), kind=kind or exe_kind(cn),
                   creation_name=cn, disabled=attr(el, "Disabled") == "True", description=attr(el, "Description"))
    e.max_errors = int(attr(el, "MaxErrorCount", "1") or 1)
    e.fail_package_on_failure = attr(el, "FailPackageOnFailure") == "True"
    e.fail_parent_on_failure = attr(el, "FailParentOnFailure") == "True"
    for pe in el.findall(d("PropertyExpression")):
        e.expressions[attr(pe, "Name")] = pe.text or ""
    e.variables = read_variables(el)
    if e.kind == "ForLoop":
        e.props.update({k: attr(el, k) for k in ("InitExpression", "EvalExpression", "AssignExpression")})
    if e.kind == "ForEach":
        _foreach(e, el)
    _task_data(e, el.find(d("ObjectData")))
    exes = el.find(d("Executables"))
    for ch in (exes if exes is not None else []):
        if local(ch.tag) == "Executable":
            e.children.append(read_executable(ch))
    pcs = el.find(d("PrecedenceConstraints"))
    for pc in (pcs if pcs is not None else []):
        if local(pc.tag) != "PrecedenceConstraint":
            continue
        e.constraints.append(Constraint(frm=attr(pc, "From"), to=attr(pc, "To"), value=int(attr(pc, "Value", "0") or 0),
                                        eval_op=int(attr(pc, "EvalOp", "2") or 2), expression=attr(pc, "Expression"),
                                        logical_and=attr(pc, "LogicalAnd") == "True"))
    hs = el.find(d("EventHandlers"))
    for h in (hs if hs is not None else []):
        hx = read_executable(h, kind="Handler")
        hx.name = attr(h, "EventName") or attr(h, "CreationName")
        e.handlers[hx.name] = hx
    return e


# ---------------------------------------------------------------- data flow

_CLASS = {
    "MICROSOFT.OLEDBSOURCE": "OleDbSource", "MICROSOFT.OLEDBDESTINATION": "OleDbDestination", "MICROSOFT.FLATFILESOURCE": "FlatFileSource",
    "MICROSOFT.FLATFILEDESTINATION": "FlatFileDestination", "MICROSOFT.EXCELSOURCE": "ExcelSource", "MICROSOFT.EXCELDESTINATION": "ExcelDestination",
    "MICROSOFT.DERIVEDCOLUMN": "DerivedColumn", "MICROSOFT.CONDITIONALSPLIT": "ConditionalSplit", "MICROSOFT.LOOKUP": "Lookup",
    "MICROSOFT.MERGEJOIN": "MergeJoin", "MICROSOFT.UNIONALL": "UnionAll", "MICROSOFT.AGGREGATE": "Aggregate", "MICROSOFT.SORT": "Sort",
    "MICROSOFT.DATACONVERT": "DataConversion", "MICROSOFT.MULTICAST": "Multicast", "MICROSOFT.ROWCOUNT": "RowCount", "MICROSOFT.SCD": "SCD",
    "MICROSOFT.OLEDBCOMMAND": "OleDbCommand", "MICROSOFT.MERGE": "Merge", "MICROSOFT.CHARACTERMAP": "CharacterMap", "MICROSOFT.COPYMAP": "CopyColumn",
    "MICROSOFT.PIVOT": "Pivot", "MICROSOFT.UNPIVOT": "Unpivot", "MICROSOFT.FUZZYLOOKUP": "FuzzyLookup", "MICROSOFT.FUZZYGROUPING": "FuzzyGrouping",
    "MICROSOFT.TERMEXTRACTION": "TermExtraction", "MICROSOFT.AUDIT": "Audit", "MICROSOFT.PERCENTAGESAMPLING": "PercentageSampling",
    "MICROSOFT.ROWSAMPLING": "RowSampling", "MICROSOFT.RAWSOURCE": "RawSource", "MICROSOFT.RAWDESTINATION": "RawDestination",
    "MICROSOFT.RECORDSETDESTINATION": "RecordsetDestination", "MICROSOFT.XMLSOURCEADAPTER": "XmlSource", "MICROSOFT.CACHETRANSFORM": "CacheTransform",
    "MICROSOFT.BALANCEDDATADISTRIBUTOR": "BalancedDataDistributor", "MICROSOFT.SQLSERVERDESTINATION": "SqlServerDestination",
    # format 6 GUIDs confirmed by sample contactInfo (PKT StgOrderProvenance.dtsx)
    "{165A526D-D5DE-47FF-96A6-F8274C19826B}": "OleDbSource", "{4ADA7EAA-136C-4215-8098-D7A7C27FC0D1}": "OleDbDestination",
    "{62B1106C-7DB8-4EC8-ADD6-4C664DFFC54A}": "DataConversion", "{49928E82-9C4E-49F0-AABE-3812B82707EC}": "DerivedColumn",
}
_MANAGED = {"DATAREADERSOURCEADAPTER": "AdoNetSource", "ADONETDESTINATION": "AdoNetDestination", "SCRIPTCOMPONENTHOST": "ScriptComponent",
            "ODATASOURCE": "ODataSource", "ODBCSOURCE": "OdbcSource", "ODBCDESTINATION": "OdbcDestination"}
_CONTACT = {"OLE DB SOURCE": "OleDbSource", "OLE DB DESTINATION": "OleDbDestination", "FLAT FILE SOURCE": "FlatFileSource",
            "FLAT FILE DESTINATION": "FlatFileDestination", "DERIVED COLUMN": "DerivedColumn", "CONDITIONAL SPLIT": "ConditionalSplit",
            "LOOKUP": "Lookup", "MERGE JOIN": "MergeJoin", "UNION ALL": "UnionAll", "AGGREGATE": "Aggregate", "SORT": "Sort",
            "DATA CONVERSION": "DataConversion", "MULTICAST": "Multicast", "ROW COUNT": "RowCount", "EXCEL SOURCE": "ExcelSource",
            "EXCEL DESTINATION": "ExcelDestination", "SLOWLY CHANGING DIMENSION": "SCD", "OLE DB COMMAND": "OleDbCommand"}


def _props(el) -> dict:
    out = {}
    ps = el.find("properties")
    for p in (ps if ps is not None else []):
        out[p.get("name", "")] = p.text or ""
    return out


def _column(c, is_input: bool) -> Column:
    return Column(lineage=c.get("lineageId", c.get("id", "")), name=c.get("cachedName" if is_input else "name") or c.get("name", ""),
                  dtype=c.get("cachedDataType" if is_input else "dataType", c.get("dataType", "")),
                  length=int(c.get("cachedLength" if is_input else "length", c.get("length", "0")) or 0),
                  precision=int(c.get("cachedPrecision" if is_input else "precision", c.get("precision", "0")) or 0),
                  scale=int(c.get("cachedScale" if is_input else "scale", c.get("scale", "0")) or 0),
                  codepage=int(c.get("cachedCodepage" if is_input else "codePage", c.get("codePage", "0")) or 0),
                  props=_props(c), ref=c.get("refId", c.get("id", "")), upstream=c.get("lineageId", "") if is_input else "",
                  external=c.get("externalMetadataColumnId", ""), sort_key=int(c.get("cachedSortKeyPosition" if is_input else "sortKeyPosition", "0") or 0))


def read_dataflow(el) -> DataFlow:
    df = DataFlow()
    comps = el.find("components")
    for c in (comps if comps is not None else []):
        cid = c.get("componentClassID", "")
        props = _props(c)
        cls = _CLASS.get(cid.upper())
        if cid.upper().endswith("MANAGEDCOMPONENTHOST") or cid.upper() == "{874F7595-FB5F-40FF-96AF-FBFF8250E3EF}":
            utn = props.get("UserComponentTypeName", "").upper()
            cls = next((v for k, v in _MANAGED.items() if k in utn), None)
        if cls is None:
            ci = c.get("contactInfo", "").split(";")[0].strip().upper()
            cls = _CONTACT.get(ci, cid)
        comp = Component(ref=c.get("refId", c.get("id", "")), name=xml_unescape(c.get("name", "")), cls=cls, class_id=cid, props=props)
        cs = c.find("connections")
        for cn in (cs if cs is not None else []):
            comp.connections[cn.get("name", "")] = cn.get("connectionManagerRefId") or cn.get("connectionManagerID", "")
        ins = c.find("inputs")
        for i in (ins if ins is not None else []):
            port = Port(ref=i.get("refId", i.get("id", "")), name=i.get("name", ""), props=_props(i))
            ic = i.find("inputColumns")
            port.columns = [_column(x, True) for x in (ic if ic is not None else [])]
            em = i.find("externalMetadataColumns")
            port.external = [{"ref": x.get("refId", x.get("id", "")), "name": x.get("name", ""), "dtype": x.get("dataType", ""),
                              "length": int(x.get("length", "0") or 0)} for x in (em if em is not None else [])]
            comp.inputs.append(port)
        outs = c.find("outputs")
        for o in (outs if outs is not None else []):
            port = Port(ref=o.get("refId", o.get("id", "")), name=o.get("name", ""), props=_props(o), is_error=o.get("isErrorOut") == "true",
                        sync_input=o.get("synchronousInputId", ""), exclusion_group=int(o.get("exclusionGroup", "0") or 0))
            port.props["_errorRowDisposition"] = o.get("errorRowDisposition", "")
            oc = o.find("outputColumns")
            port.columns = [_column(x, False) for x in (oc if oc is not None else [])]
            em = o.find("externalMetadataColumns")
            port.external = [{"ref": x.get("refId", x.get("id", "")), "name": x.get("name", ""), "dtype": x.get("dataType", ""),
                              "length": int(x.get("length", "0") or 0)} for x in (em if em is not None else [])]
            comp.outputs.append(port)
        df.components[comp.ref] = comp
    ps = el.find("paths")
    for p in (ps if ps is not None else []):
        df.paths.append((p.get("startId", ""), p.get("endId", "")))
    return df


# ---------------------------------------------------------------- packages and projects

def read_package(text: str, file: str) -> Package:
    root = ET.fromstring(text)
    fmt = 0
    for p in root.findall(d("Property")):
        if attr(p, "Name") == "PackageFormatVersion":
            fmt = int(p.text or 0)
    name = Path(file).stem
    pkg = Package(name=attr(root, "ObjectName") or name, file=Path(file).name, format_version=fmt, protection=attr(root, "ProtectionLevel"))
    if fmt and fmt < 6:
        pkg.notes.append(f"PackageFormatVersion {fmt} (SQL Server 2008 or older) is not read: upgrade the project in SSDT first")
        pkg.root = Executable(ref="Package", name=pkg.name, kind="Package")
        return pkg
    cms = root.find(d("ConnectionManagers"))
    for c in (cms if cms is not None else []):
        pkg.connections.append(read_conn(c, "package"))
    pkg.params = read_package_params(root)
    pkg.root = read_executable(root, kind="Package")
    pkg.variables = pkg.root.variables
    return pkg


_MANIFEST_RE = re.compile(r"<SSIS:Project\b.*?</SSIS:Project>", re.S)


def read_manifest(text: str, proj: Project) -> dict:
    """The project manifest (`@Project.manifest`, or embedded in a .dtproj): its name, entry points and `CM.*` connection parameters."""
    m = _MANIFEST_RE.search(text)
    if not m:
        return {}
    root = ET.fromstring(m.group())
    info = {"entry": {}, "cm_params": {}}
    for p in root.iter(s("Property")):
        if attr(p, "Name") == "Name" and p.text and proj.name == "ssis_project":
            proj.name = p.text
            break
    for p in root.iter(s("Package")):
        info["entry"][attr(p, "Name")] = attr(p, "EntryPoint", "1") == "1"
    for p in root.iter(s("Parameter")):
        nm = attr(p, "Name")
        if nm.startswith("CM."):
            props = {attr(pr, "Name"): (pr.text or "") for pr in p.iter(s("Property"))}
            info["cm_params"][nm] = None if props.get("Sensitive") == "1" else props.get("Value")
    return info


_ARG = re.compile(r"@(\w+)\s*=\s*(N?'(?:[^']|'')*'|[\w.\-]+)", re.I)


def _args(text: str) -> dict:
    out = {}
    for k, v in _ARG.findall(text):
        v = v.strip()
        if v.upper().startswith("N'"):
            v = v[1:]
        if v.startswith("'"):
            v = v[1:-1].replace("''", "'")
        out[k.lower()] = v
    return out


def read_environment_script(text: str, file: str) -> list[Environment]:
    """An SSMS 'Script' of an SSISDB environment, or the deployment script that creates one. Sensitive values are never kept."""
    envs: dict[str, Environment] = {}
    cur = None
    for m in re.finditer(r"create_environment\b(?!_)|create_environment_variable|set_object_parameter_value", text, re.I):
        kind = m.group().lower()
        end = re.search(r"\bEXEC\b|\bGO\b", text[m.end():], re.I)
        body = text[m.end(): m.end() + (end.start() if end else len(text))]
        a = _args(body)
        if kind == "create_environment":
            cur = envs.setdefault(a.get("environment_name", Path(file).stem), Environment(name=a.get("environment_name", Path(file).stem),
                                                                                          folder=a.get("folder_name", "")))
        elif kind == "create_environment_variable":
            env = envs.get(a.get("environment_name", "")) or cur or envs.setdefault(Path(file).stem, Environment(name=Path(file).stem))
            sens = a.get("sensitive", "0").lower() in ("1", "true")
            env.variables.append(EnvVariable(name=a.get("variable_name", ""), dtype=a.get("data_type", "String"),
                                             value=None if sens else a.get("value"), sensitive=sens))
        else:
            if a.get("value_type", "").upper() == "R":
                env = cur or (list(envs.values())[-1] if envs else None)
                if env is not None:
                    scope = "Project" if a.get("object_type") == "20" else "Package"
                    env.references[f"${scope}::{a.get('parameter_name', '')}"] = a.get("parameter_value", "")
    return list(envs.values())


def _add_text(proj: Project, name: str, text: str) -> None:
    low = name.lower()
    if low.endswith(".dtsx"):
        pkg = read_package(text, name)
        proj.packages[pkg.file] = pkg
    elif low.endswith(".conmgr"):
        c = read_conn(ET.fromstring(text), "project")
        if not any(x.id == c.id for x in proj.connections):
            proj.connections.append(c)
    elif low.endswith(".params"):
        proj.params = read_project_params(text)
    elif low.endswith((".manifest", ".dtproj")):
        info = read_manifest(text, proj)
        proj._manifest = info  # type: ignore[attr-defined]
        if low.endswith(".dtproj"):
            mm = re.search(r"<DeploymentModel>(\w+)</DeploymentModel>", text)
            if mm:
                proj.model = mm.group(1)
    elif low.endswith(".sql"):
        if re.search(r"create_environment", text, re.I):
            proj.environments.extend(read_environment_script(text, name))


def load(path: str | Path) -> Project:
    p = Path(path)
    proj = Project(source=str(p))
    proj._manifest = {}  # type: ignore[attr-defined]
    files: list[tuple[str, str]] = []
    if p.is_file() and p.suffix.lower() == ".ispac":
        files += _ispac(p.read_bytes())
    elif p.is_file() and p.suffix.lower() != ".dtproj":
        files.append((p.name, p.read_text(encoding="utf-8-sig")))
    else:
        # a folder, or a .dtproj: the SSDT project folder it describes (its packages, .conmgr and .params sit beside it)
        only = p if p.is_file() else None
        p = p.parent if only else p
        for f in sorted(p.rglob("*")):
            if only and f.suffix.lower() == ".dtproj" and f != only:
                continue
            if not f.is_file() or any(part in ("bin", "obj") for part in f.relative_to(p).parts[:-1]) and f.suffix.lower() != ".ispac":
                continue
            if f.suffix.lower() == ".ispac":
                files += _ispac(f.read_bytes())
            elif f.suffix.lower() in (".dtsx", ".conmgr", ".params", ".manifest", ".dtproj", ".sql"):
                files.append((f.name, f.read_text(encoding="utf-8-sig")))
    order = {".params": 0, ".conmgr": 1, ".dtproj": 2, ".manifest": 2, ".dtsx": 3, ".sql": 4}
    for name, text in sorted(files, key=lambda x: order.get(Path(x[0]).suffix.lower(), 9)):
        if Path(name).suffix.lower() == ".dtsx" and name in proj.packages:
            continue
        _add_text(proj, name, text)
    info = getattr(proj, "_manifest", {}) or {}
    for fname, ep in (info.get("entry") or {}).items():
        if fname in proj.packages:
            proj.packages[fname].entry_point = ep
    for c in proj.connections:
        for k, v in (info.get("cm_params") or {}).items():
            if k == f"CM.{c.name}.ConnectionString" and v and not c.conn_str:
                c.conn_str, dropped = strip_secrets(v)
                c.secrets += dropped
    for pkg in proj.packages.values():
        for c in pkg.connections:
            proj.secrets += [f"{pkg.file}: connection {c.name}: {x}" for x in c.secrets]
        proj.secrets += [f"{pkg.file}: parameter {x.name} (sensitive)" for x in pkg.params if x.sensitive]
    proj.secrets += [f"project connection {c.name}: {x}" for c in proj.connections for x in c.secrets]
    proj.secrets += [f"project parameter {x.name} (sensitive)" for x in proj.params if x.sensitive]
    if proj.name == "ssis_project" and p.is_file():
        proj.name = p.stem
    elif proj.name == "ssis_project":
        proj.name = p.name
    return proj


def _ispac(data: bytes) -> list[tuple[str, str]]:
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in z.namelist():
            base = n.rsplit("/", 1)[-1]
            if base.lower().endswith((".dtsx", ".conmgr", ".params", ".manifest")):
                from urllib.parse import unquote
                out.append((unquote(base), z.read(n).decode("utf-8-sig")))
    return out
