"""Write the SSIS sample projects under tests/fixtures (run: uv run python tools/make_samples.py).

The packages are written for the tests, not copied, in the XML layout real SSDT files have (format 8 unless noted). Their shapes come from public,
MIT-licensed samples: `wwi_daily_etl/` follows microsoft/sql-server-samples wide-world-importers/wwi-ssis (DailyETLMain.dtsx: the same task names,
SQL and six-step container pattern, two of its thirteen containers); `cookbook/` follows the task and component shapes of
PacktPublishing/SQL-Server-2017-Integration-Services-Cookbook (Execute Package with parameter assignment, Foreach file loops, the data flow
transformations, SCD, event handlers, project parameters bound to connection managers). Element and attribute names are the ones documented in
[MS-DTSX2] and seen in those files. tests/fixtures/README.md says the same.
"""
from __future__ import annotations

import uuid
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

ROOT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
NS = 'xmlns:DTS="www.microsoft.com/SqlServer/Dts"'


def gid(*parts: str) -> str:
    return "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, "ssis-sample/" + "/".join(parts))).upper() + "}"


def a(v) -> str:
    return quoteattr(str(v))


# ---------------------------------------------------------------- control flow

class Exe:
    def __init__(self, ref, name, cn, desc="", attrs=None, data="", children=(), constraints=(), exprs=None, variables=(), handlers=(), extra_pre="",
                 extra_post="", et=None):
        self.ref, self.name, self.cn, self.desc = ref, name, cn, desc
        self.attrs, self.data, self.children, self.constraints = attrs or {}, data, list(children), list(constraints)
        self.exprs, self.variables, self.handlers = exprs or {}, list(variables), list(handlers)
        self.extra_pre, self.extra_post, self.et = extra_pre, extra_post, et or cn

    def xml(self, ind="  ") -> str:
        at = "".join(f"\n{ind}  DTS:{k}={a(v)}" for k, v in self.attrs.items())
        s = (f"{ind}<DTS:Executable\n{ind}  DTS:refId={a(self.ref)}\n{ind}  DTS:CreationName={a(self.cn)}\n{ind}  DTS:Description={a(self.desc)}"
             f"\n{ind}  DTS:DTSID={a(gid(self.ref))}\n{ind}  DTS:ExecutableType={a(self.et)}{at}\n{ind}  DTS:LocaleID=\"-1\"\n{ind}  DTS:ObjectName={a(self.name)}>\n")
        for k, v in self.exprs.items():
            s += f"{ind}  <DTS:PropertyExpression\n{ind}    DTS:Name={a(k)}>{escape(v)}</DTS:PropertyExpression>\n"
        s += self.extra_pre
        s += variables_xml(self.variables, ind + "  ")
        if self.children:
            s += f"{ind}  <DTS:Executables>\n" + "".join(c.xml(ind + "    ") for c in self.children) + f"{ind}  </DTS:Executables>\n"
        if self.data:
            s += f"{ind}  <DTS:ObjectData>\n{self.data}\n{ind}  </DTS:ObjectData>\n"
        if self.constraints:
            s += f"{ind}  <DTS:PrecedenceConstraints>\n" + "".join(c.xml(self.ref, ind + "    ") for c in self.constraints) + f"{ind}  </DTS:PrecedenceConstraints>\n"
        s += self.extra_post
        if self.handlers:
            s += f"{ind}  <DTS:EventHandlers>\n" + "".join(h.xml(self.ref, ind + "    ") for h in self.handlers) + f"{ind}  </DTS:EventHandlers>\n"
        return s + f"{ind}</DTS:Executable>\n"


class Con:
    def __init__(self, frm, to, value=None, expr=None, eval_op=None, n=0):
        self.frm, self.to, self.value, self.expr, self.eval_op, self.n = frm, to, value, expr, eval_op, n

    def xml(self, parent, ind) -> str:
        nm = "Constraint" + (f" {self.n}" if self.n else "")
        s = (f"{ind}<DTS:PrecedenceConstraint\n{ind}  DTS:refId={a(parent + '.PrecedenceConstraints[' + nm + ']')}\n{ind}  DTS:CreationName=\"\""
             f"\n{ind}  DTS:DTSID={a(gid(parent, nm))}")
        if self.eval_op:
            s += f"\n{ind}  DTS:EvalOp=\"{self.eval_op}\""
        if self.expr:
            s += f"\n{ind}  DTS:Expression={a(self.expr)}"
        s += f"\n{ind}  DTS:From={a(self.frm)}\n{ind}  DTS:LogicalAnd=\"True\"\n{ind}  DTS:ObjectName={a(nm)}\n{ind}  DTS:To={a(self.to)}"
        if self.value is not None:
            s += f"\n{ind}  DTS:Value=\"{self.value}\""
        return s + " />\n"


class Handler:
    def __init__(self, event, children, constraints=()):
        self.event, self.children, self.constraints = event, children, list(constraints)

    def xml(self, parent, ind) -> str:
        ref = f"{parent}.EventHandlers[{self.event}]"
        s = (f"{ind}<DTS:EventHandler\n{ind}  DTS:refId={a(ref)}\n{ind}  DTS:CreationName={a(self.event)}\n{ind}  DTS:DTSID={a(gid(ref))}"
             f"\n{ind}  DTS:EventID=\"0\"\n{ind}  DTS:EventName={a(self.event)}\n{ind}  DTS:LocaleID=\"-1\">\n{ind}  <DTS:Variables />\n")
        s += f"{ind}  <DTS:Executables>\n" + "".join(c.xml(ind + "    ") for c in self.children) + f"{ind}  </DTS:Executables>\n"
        if self.constraints:
            s += f"{ind}  <DTS:PrecedenceConstraints>\n" + "".join(c.xml(ref, ind + "    ") for c in self.constraints) + f"{ind}  </DTS:PrecedenceConstraints>\n"
        return s + f"{ind}</DTS:EventHandler>\n"


def variables_xml(vs, ind) -> str:
    if not vs:
        return f"{ind}<DTS:Variables />\n"
    s = f"{ind}<DTS:Variables>\n"
    for name, dtype, value, *rest in vs:
        expr = rest[0] if rest else None
        s += (f"{ind}  <DTS:Variable\n{ind}    DTS:CreationName=\"\"\n{ind}    DTS:DTSID={a(gid('var', name))}"
              + (f"\n{ind}    DTS:EvaluateAsExpression=\"True\"\n{ind}    DTS:Expression={a(expr)}" if expr else "")
              + f"\n{ind}    DTS:IncludeInDebugDump=\"6789\"\n{ind}    DTS:Namespace=\"User\"\n{ind}    DTS:ObjectName={a(name)}>\n"
              f"{ind}    <DTS:VariableValue\n{ind}      DTS:DataType=\"{dtype}\">{escape(str(value))}</DTS:VariableValue>\n{ind}  </DTS:Variable>\n")
    return s + f"{ind}</DTS:Variables>\n"


def sql_task(ref, name, conn_id, sql, result="ResultSetType_None", results=(), params=(), fmt=8, exprs=None):
    body = "".join(f'\n          <SQLTask:ResultBinding\n            SQLTask:ResultName={a(r)}\n            SQLTask:DtsVariableName={a(v)} />' for r, v in results)
    body += "".join(f'\n          <SQLTask:ParameterBinding\n            SQLTask:ParameterName={a(n)}\n            SQLTask:DtsVariableName={a(v)}'
                    f'\n            SQLTask:ParameterDirection={a(d)}\n            SQLTask:DataType="{t}"\n            SQLTask:ParameterSize="-1" />' for n, v, d, t in params)
    rt = f"\n          SQLTask:ResultType={a(result)}" if result != "ResultSetType_None" else ""
    data = (f'        <SQLTask:SqlTaskData\n          SQLTask:Connection={a(conn_id)}\n          SQLTask:SqlStatementSource={a(sql)}{rt} '
            f'xmlns:SQLTask="www.microsoft.com/sqlserver/dts/tasks/sqltask">{body}\n        </SQLTask:SqlTaskData>')
    cn = "Microsoft.ExecuteSQLTask" if fmt == 8 else ("Microsoft.SqlServer.Dts.Tasks.ExecuteSQLTask.ExecuteSQLTask, Microsoft.SqlServer.SQLTask, "
                                                      "Version=11.0.0.0, Culture=neutral, PublicKeyToken=89845dcd8080cc91")
    return Exe(ref, name, cn, "Execute SQL Task", data=data, exprs=exprs)


def expr_task(ref, name, expression):
    return Exe(ref, name, "Microsoft.ExpressionTask", "Expression Task", data=f"        <ExpressionTask\n          Expression={a(expression)} />")


def seq(ref, name, children, constraints):
    return Exe(ref, name, "STOCK:SEQUENCE", "Sequence Container", children=children, constraints=constraints)


def dataflow(ref, name, components, paths, fmt=8):
    data = '        <pipeline\n          version="1">\n          <components>\n' + "".join(components) + '          </components>\n'
    if paths:
        data += '          <paths>\n' + "".join(
            f'            <path\n              refId={a(ref + ".Paths[" + pn + "]")}\n              endId={a(end)}\n              name={a(pn)}\n              startId={a(start)} />\n'
            for pn, start, end in paths) + '          </paths>\n'
    data += '        </pipeline>'
    return Exe(ref, name, "Microsoft.Pipeline" if fmt == 8 else "SSIS.Pipeline.3", "Data Flow Task", data=data)


# ---------------------------------------------------------------- data flow components

def props(d: dict) -> str:
    if not d:
        return ""
    s = "              <properties>\n"
    for k, v in d.items():
        dt = "System.Int32" if isinstance(v, int) and not isinstance(v, bool) else "System.Boolean" if isinstance(v, bool) else "System.String"
        vv = str(v).lower() if isinstance(v, bool) else str(v)
        s += f'                <property\n                  dataType="{dt}"\n                  name={a(k)}>{escape(vv)}</property>\n'
    return s + "              </properties>\n"


def col_props(d: dict, ind) -> str:
    if not d:
        return ""
    s = f"{ind}<properties>\n"
    for k, v in d.items():
        cid = ' containsID="true"' if str(v).startswith("#{") or k in ("Expression",) else ""
        s += f'{ind}  <property{cid}\n{ind}    dataType="{"System.Int32" if isinstance(v, int) else "System.String"}"\n{ind}    name={a(k)}>{escape(str(v))}</property>\n'
    return s + f"{ind}</properties>\n"


class Comp:
    """A pipeline component. cols: output columns (name, dataType, length[, props]); ext: external columns."""

    def __init__(self, df_ref, name, cls, contact, p=None, conn=None, inputs=(), outputs=()):
        self.ref = f"{df_ref}\\{name}"
        self.name, self.cls, self.contact, self.p, self.conn = name, cls, contact, p or {}, conn
        self.inputs, self.outputs = list(inputs), list(outputs)

    def out_ref(self, out):
        return f"{self.ref}.Outputs[{out}]"

    def in_ref(self, inp):
        return f"{self.ref}.Inputs[{inp}]"

    def col(self, out, col):
        return f"{self.ref}.Outputs[{out}].Columns[{col}]"

    def xml(self) -> str:
        s = (f'            <component\n              refId={a(self.ref)}\n              componentClassID={a(self.cls)}\n'
             f'              contactInfo={a(self.contact + ";Microsoft Corporation; Microsoft SQL Server; (C) Microsoft Corporation; All Rights Reserved; http://www.microsoft.com/sql/support;0")}\n'
             f'              description={a(self.contact)}\n              name={a(self.name)}\n              version="1">\n')
        s += props(self.p)
        if self.conn:
            cname, cm_ref, cm_id = self.conn
            s += (f'              <connections>\n                <connection\n                  refId={a(self.ref + ".Connections[" + cname + "]")}\n'
                  f'                  connectionManagerID={a(cm_id + (":external" if cm_ref.startswith("Project") else ""))}\n'
                  f'                  connectionManagerRefId={a(cm_ref)}\n                  name={a(cname)} />\n              </connections>\n')
        if self.inputs:
            s += "              <inputs>\n"
            for inp in self.inputs:
                iname, cols, ext, iprops = inp["name"], inp.get("cols", []), inp.get("ext", []), inp.get("props", {})
                s += f'                <input\n                  refId={a(self.in_ref(iname))}\n                  name={a(iname)}>\n'
                s += col_props(iprops, "                  ")
                if cols:
                    s += "                  <inputColumns>\n"
                    for c in cols:
                        nm, lineage, dt, ln = c[0], c[1], c[2], c[3]
                        cp = c[4] if len(c) > 4 else {}
                        exto = c[5] if len(c) > 5 else None
                        s += (f'                    <inputColumn\n                      refId={a(self.in_ref(iname) + ".Columns[" + nm + "]")}\n'
                              f'                      cachedDataType="{dt}"\n' + (f'                      cachedLength="{ln}"\n' if ln else "")
                              + f'                      cachedName={a(nm)}\n'
                              + (f'                      cachedSortKeyPosition="{cp.pop("_sort")}"\n' if "_sort" in cp else "")
                              + (f'                      externalMetadataColumnId={a(self.in_ref(iname) + ".ExternalColumns[" + exto + "]")}\n' if exto else "")
                              + f'                      lineageId={a(lineage)}' + (">\n" + col_props(cp, "                      ") + "                    </inputColumn>\n" if cp else " />\n"))
                    s += "                  </inputColumns>\n"
                if ext:
                    s += '                  <externalMetadataColumns\n                    isUsed="True">\n'
                    for nm, dt, ln in ext:
                        s += (f'                    <externalMetadataColumn\n                      refId={a(self.in_ref(iname) + ".ExternalColumns[" + nm + "]")}\n'
                              f'                      dataType="{dt}"\n' + (f'                      length="{ln}"\n' if ln else "") + f'                      name={a(nm)} />\n')
                    s += "                  </externalMetadataColumns>\n"
                s += "                </input>\n"
            s += "              </inputs>\n"
        if self.outputs:
            s += "              <outputs>\n"
            for out in self.outputs:
                oname, cols, ext = out["name"], out.get("cols", []), out.get("ext", [])
                extra = ""
                if out.get("sync"):
                    extra += f'\n                  synchronousInputId={a(self.in_ref(out["sync"]))}'
                if out.get("error"):
                    extra += '\n                  isErrorOut="true"'
                if out.get("excl"):
                    extra += f'\n                  exclusionGroup="{out["excl"]}"'
                if out.get("disp"):
                    extra += f'\n                  errorRowDisposition={a(out["disp"])}'
                s += f'                <output\n                  refId={a(self.out_ref(oname))}{extra}\n                  name={a(oname)}>\n'
                s += col_props(out.get("props", {}), "                  ")
                if cols:
                    s += "                  <outputColumns>\n"
                    for c in cols:
                        nm, dt, ln = c[0], c[1], c[2]
                        cp = dict(c[3]) if len(c) > 3 else {}
                        exto = cp.pop("_ext", nm if ext else None)
                        prec = cp.pop("_precision", None)
                        scale = cp.pop("_scale", None)
                        s += (f'                    <outputColumn\n                      refId={a(self.col(oname, nm))}\n                      dataType="{dt}"\n'
                              + (f'                      length="{ln}"\n' if ln else "") + (f'                      precision="{prec}"\n' if prec else "")
                              + (f'                      scale="{scale}"\n' if scale else "")
                              + (f'                      externalMetadataColumnId={a(self.out_ref(oname) + ".ExternalColumns[" + exto + "]")}\n' if exto else "")
                              + f'                      lineageId={a(self.col(oname, nm))}\n                      name={a(nm)}'
                              + (">\n" + col_props(cp, "                      ") + "                    </outputColumn>\n" if cp else " />\n"))
                    s += "                  </outputColumns>\n"
                if ext:
                    s += '                  <externalMetadataColumns\n                    isUsed="True">\n'
                    for nm, dt, ln in ext:
                        s += (f'                    <externalMetadataColumn\n                      refId={a(self.out_ref(oname) + ".ExternalColumns[" + nm + "]")}\n'
                              f'                      dataType="{dt}"\n' + (f'                      length="{ln}"\n' if ln else "") + f'                      name={a(nm)} />\n')
                    s += "                  </externalMetadataColumns>\n"
                s += "                </output>\n"
            s += "              </outputs>\n"
        return s + "            </component>\n"


# ---------------------------------------------------------------- packages, connection managers, project files

def conmgr(name, kind, conn_str, expr=None, inner_extra="", scope_ref=None, inner_attrs=""):
    ref = scope_ref or f"Package.ConnectionManagers[{name}]"
    pe = f'  <DTS:PropertyExpression\n    DTS:Name="ConnectionString">{escape(expr)}</DTS:PropertyExpression>\n' if expr else ""
    body = (f'  <DTS:ObjectData>\n    <DTS:ConnectionManager{inner_attrs}\n      DTS:ConnectionString={a(conn_str)}' +
            (f">\n{inner_extra}    </DTS:ConnectionManager>\n" if inner_extra else " />\n") + "  </DTS:ObjectData>\n")
    return (f'<DTS:ConnectionManager\n  DTS:refId={a(ref)}\n  DTS:CreationName={a(kind)}\n  DTS:DTSID={a(gid("cm", name))}\n  DTS:ObjectName={a(name)}>\n'
            + pe + body + "</DTS:ConnectionManager>\n")


def project_conmgr(name, kind, conn_str, expr=None):
    pe = f'  <DTS:PropertyExpression\n    DTS:Name="ConnectionString">{escape(expr)}</DTS:PropertyExpression>\n' if expr else ""
    return (f'<?xml version="1.0"?>\n<DTS:ConnectionManager {NS}\n  DTS:ObjectName={a(name)}\n  DTS:DTSID={a(gid("cm", name))}\n  DTS:CreationName={a(kind)}>\n'
            + pe + f'  <DTS:ObjectData>\n    <DTS:ConnectionManager\n      DTS:ConnectionString={a(conn_str)} />\n  </DTS:ObjectData>\n</DTS:ConnectionManager>')


def flat_cm(name, path, cols, delim=",", header=True, qualifier='_x0022_'):
    fc = ""
    for i, (cn, dt, w) in enumerate(cols):
        d = "_x000D__x000A_" if i == len(cols) - 1 else delim
        fc += (f'        <DTS:FlatFileColumn\n          DTS:ColumnType="Delimited"\n          DTS:ColumnDelimiter={a(d)}\n          DTS:MaximumWidth="{w}"\n'
               f'          DTS:DataType="{dt}"\n          DTS:TextQualified="True"\n          DTS:ObjectName={a(cn)}\n          DTS:DTSID={a(gid("ffc", name, cn))}\n'
               f'          DTS:CreationName="" />\n')
    attrs = (f'\n      DTS:Format="Delimited"\n      DTS:LocaleID="1033"\n      DTS:HeaderRowDelimiter="_x000D__x000A_"\n      DTS:ColumnNamesInFirstDataRow={a(str(header))}'
             f'\n      DTS:RowDelimiter=""\n      DTS:TextQualifier={a(qualifier)}\n      DTS:CodePage="1252"')
    return conmgr(name, "FLATFILE", path, inner_extra=f"      <DTS:FlatFileColumns>\n{fc}      </DTS:FlatFileColumns>\n", inner_attrs=attrs)


def package(name, children, constraints=(), cms=(), params=(), variables=(), handlers=(), fmt=8):
    cn = "Microsoft.Package" if fmt == 8 else "SSIS.Package.3"
    pp = ""
    if params:
        pp = "  <DTS:PackageParameters>\n"
        for pn, dt, val in params:
            pp += (f'    <DTS:PackageParameter\n      DTS:CreationName=""\n      DTS:DataType="{dt}"\n      DTS:DTSID={a(gid("pp", name, pn))}\n      DTS:ObjectName={a(pn)}>\n'
                   f'      <DTS:Property\n        DTS:DataType="{dt}"\n        DTS:Name="ParameterValue">{escape(str(val))}</DTS:Property>\n    </DTS:PackageParameter>\n')
        pp += "  </DTS:PackageParameters>\n"
    root = Exe("Package", name, cn, "SSIS Package Object", attrs={"PackageType": "5", "ProtectionLevel": "0"},
               children=children, constraints=constraints, variables=variables, handlers=handlers, et=cn)
    body = root.xml("")
    head, rest = body.split(">\n", 1)
    head = head.replace("<DTS:Executable", f"<DTS:Executable {NS}", 1)
    prop = f'  <DTS:Property\n    DTS:Name="PackageFormatVersion">{fmt}</DTS:Property>\n'
    cm = ("  <DTS:ConnectionManagers>\n" + "".join("    " + ln + "\n" for c in cms for ln in c.strip().splitlines()) + "  </DTS:ConnectionManagers>\n") if cms else ""
    return '<?xml version="1.0"?>\n' + head + ">\n" + prop + cm + pp + rest


def manifest(project, packages, cms, params=""):
    pk = "".join(f'      <SSIS:Package SSIS:Name={a(p)} SSIS:EntryPoint="{1 if ep else 0}" />\n' for p, ep in packages)
    cm = "".join(f'      <SSIS:ConnectionManager SSIS:Name={a(c + ".conmgr")} />\n' for c in cms)
    return (f'<SSIS:Project SSIS:ProtectionLevel="DontSaveSensitive" xmlns:SSIS="www.microsoft.com/SqlServer/SSIS">\n    <SSIS:Properties>\n'
            f'      <SSIS:Property SSIS:Name="ID">{gid("project", project)}</SSIS:Property>\n      <SSIS:Property SSIS:Name="Name">{escape(project)}</SSIS:Property>\n'
            f'    </SSIS:Properties>\n    <SSIS:Packages>\n{pk}    </SSIS:Packages>\n    <SSIS:ConnectionManagers>\n{cm}    </SSIS:ConnectionManagers>\n'
            f'{params}  </SSIS:Project>')


def dtproj(project, packages, cms):
    return (f'<?xml version="1.0" encoding="utf-8"?>\n<Project xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">\n'
            f'  <DeploymentModel>Project</DeploymentModel>\n  <ProductVersion>15.0.2000.170</ProductVersion>\n  <SchemaVersion>9.0.1.0</SchemaVersion>\n'
            f'  <DeploymentModelSpecificContent>\n    <Manifest>\n      {manifest(project, packages, cms)}\n    </Manifest>\n  </DeploymentModelSpecificContent>\n</Project>\n')


def project_params(params):
    s = '<?xml version="1.0"?>\n<SSIS:Parameters xmlns:SSIS="www.microsoft.com/SqlServer/SSIS">\n'
    for name, typecode, value, sensitive in params:
        s += (f'  <SSIS:Parameter\n    SSIS:Name={a(name)}>\n    <SSIS:Properties>\n      <SSIS:Property\n        SSIS:Name="ID">{gid("param", name)}</SSIS:Property>\n'
              f'      <SSIS:Property\n        SSIS:Name="Required">0</SSIS:Property>\n      <SSIS:Property\n        SSIS:Name="Sensitive">{1 if sensitive else 0}</SSIS:Property>\n'
              + ("" if sensitive else f'      <SSIS:Property\n        SSIS:Name="Value">{escape(str(value))}</SSIS:Property>\n')
              + f'      <SSIS:Property\n        SSIS:Name="DataType">{typecode}</SSIS:Property>\n    </SSIS:Properties>\n  </SSIS:Parameter>\n')
    return s + "</SSIS:Parameters>\n"


# ======================================================================= wwi_daily_etl

def wwi() -> dict:
    src_id, dw_id = gid("cm", "WWI_Source_DB"), gid("cm", "WWI_DW_Destination_DB")
    files = {
        "WWI_Source_DB.conmgr": project_conmgr("WWI_Source_DB", "OLEDB", "Data Source=.;Initial Catalog=WideWorldImporters;Provider=SQLNCLI11.1;Integrated Security=SSPI;Auto Translate=False;"),
        "WWI_DW_Destination_DB.conmgr": project_conmgr("WWI_DW_Destination_DB", "OLEDB", "Data Source=.;Initial Catalog=WideWorldImportersDW;Provider=SQLNCLI11.1;Integrated Security=SSPI;Auto Translate=False;"),
        "Project.params": '<?xml version="1.0"?>\n<SSIS:Parameters xmlns:SSIS="www.microsoft.com/SqlServer/SSIS" />\n',
        "Daily ETL.dtproj": dtproj("Daily ETL", [("DailyETLMain.dtsx", True)], ["WWI_Source_DB", "WWI_DW_Destination_DB"]),
    }
    conts, cons = [], []

    def container(entity, table, n):
        ref = f"Package\\Load {entity} Dimension"
        dfref = f"{ref}\\Extract Updated {entity} Data to Staging"
        cols = [(f"WWI {entity} ID", "i4", 0), (entity, "wstr", 50), ("Valid From", "dbTimeStamp2", 0), ("Valid To", "dbTimeStamp2", 0)]
        src = Comp(dfref, f"Integration_Get{entity}Updates", "Microsoft.OLEDBSource", "OLE DB Source",
                   p={"CommandTimeout": 0, "SqlCommand": f"EXEC Integration.Get{entity}Updates ?, ?\nWITH RESULT SETS (([WWI {entity} ID] int, [{entity}] nvarchar(50), [Valid From] datetime2(7), [Valid To] datetime2(7)));",
                      "AccessMode": 2, "ParameterMapping": f'"@LastCutoff:Input",{gid("var", "LastETLCutoffTime")};"@NewCutoff:Input",{gid("var", "TargetETLCutoffTime")};'},
                   conn=("OleDbConnection", "Project.ConnectionManagers[WWI_Source_DB]", src_id),
                   outputs=[{"name": "OLE DB Source Output", "cols": cols, "ext": cols},
                            {"name": "OLE DB Source Error Output", "error": True, "cols": [("ErrorCode", "i4", 0), ("ErrorColumn", "i4", 0)]}])
        dst = Comp(dfref, f"Integration_{table}", "Microsoft.OLEDBDestination", "OLE DB Destination",
                   p={"CommandTimeout": 0, "OpenRowset": f"[Integration].[{table}]", "AccessMode": 3, "FastLoadKeepIdentity": False, "FastLoadKeepNulls": False,
                      "FastLoadOptions": "CHECK_CONSTRAINTS", "FastLoadMaxInsertCommitSize": 2147483647},
                   conn=("OleDbConnection", "Project.ConnectionManagers[WWI_DW_Destination_DB]", dw_id),
                   inputs=[{"name": "OLE DB Destination Input", "cols": [(c, src.col("OLE DB Source Output", c), t, ln, {}, c) for c, t, ln in cols], "ext": cols}])
        df = dataflow(dfref, f"Extract Updated {entity} Data to Staging", [src.xml(), dst.xml()],
                      [("OLE DB Source Output", src.out_ref("OLE DB Source Output"), dst.in_ref("OLE DB Destination Input"))])
        tasks = [
            expr_task(f"{ref}\\Set TableName to {entity}", f"Set TableName to {entity}", f'@[User::TableName] = "{entity}"'),
            sql_task(f"{ref}\\Get Lineage Key", "Get Lineage Key", dw_id, "EXEC Integration.GetLineageKey ?, ?;", "ResultSetType_SingleRow",
                     [("LineageKey", "User::LineageKey")], [("0", "User::TableName", "Input", 130), ("1", "User::TargetETLCutoffTime", "Input", 7)]),
            sql_task(f"{ref}\\Truncate {table}", f"Truncate {table}", dw_id, f"DELETE FROM Integration.{table};"),
            sql_task(f"{ref}\\Get Last {entity} ETL Cutoff Time", f"Get Last {entity} ETL Cutoff Time", dw_id, "EXEC Integration.GetLastETLCutoffTime ?;",
                     "ResultSetType_SingleRow", [("CutoffTime", "User::LastETLCutoffTime")], [("0", "User::TableName", "Input", 130)]),
            df,
            sql_task(f"{ref}\\Migrate Staged {entity} Data", f"Migrate Staged {entity} Data", dw_id, f"EXEC Integration.MigrateStaged{entity}Data;"),
        ]
        chain = [Con(tasks[i].ref, tasks[i + 1].ref, n=i) for i in range(len(tasks) - 1)]
        return seq(ref, f"Load {entity} Dimension", tasks, chain)

    top = [expr_task("Package\\Calculate ETL Cutoff Time backup", "Calculate ETL Cutoff Time backup", '@[User::TargetETLCutoffTime] = DATEADD("Minute", -5, GETUTCDATE()  )'),
           sql_task("Package\\Ensure Date Dimension includes current year", "Ensure Date Dimension includes current year", dw_id,
                    "DECLARE @YearNumber int = YEAR(SYSDATETIME());\nEXEC Integration.PopulateDateDimensionForYear @YearNumber;"),
           expr_task("Package\\Trim Any Milliseconds", "Trim Any Milliseconds",
                     '@[User::TargetETLCutoffTime] = DATEADD("Millisecond", -1 * DATEPART("Millisecond", @[User::TargetETLCutoffTime]), @[User::TargetETLCutoffTime])'),
           container("City", "City_Staging", 1), container("Customer", "Customer_Staging", 2)]
    cons = [Con(top[i].ref, top[i + 1].ref, n=i) for i in range(len(top) - 1)]
    files["DailyETLMain.dtsx"] = package("DailyETLMain", top, cons, variables=[("LastETLCutoffTime", 7, "4/11/2016 10:39:10 AM"), ("LineageKey", 3, 0),
                                                                             ("TableName", 8, ""), ("TargetETLCutoffTime", 7, "4/11/2016 10:39:10 AM")])
    return files


# ======================================================================= cookbook

def cookbook() -> dict:
    dw_id, src_id = gid("cm", "cmgr_DW"), gid("cm", "cmgr_Source")
    files = {
        "cmgr_DW.conmgr": project_conmgr("cmgr_DW", "OLEDB", "Data Source=.;Initial Catalog=AdventureWorksLTDW2016;Provider=SQLNCLI11.1;Integrated Security=SSPI;",
                                         expr="@[$Project::Cmgr_DW]"),
        "cmgr_Source.conmgr": project_conmgr("cmgr_Source", "OLEDB", "Data Source=.;Initial Catalog=AdventureWorksLT2016;Provider=SQLNCLI11.1;User ID=etl;Password=not-a-real-secret;"),
        "Project.params": project_params([("Cmgr_DW", 18, "Data Source=.;Initial Catalog=AdventureWorksLTDW2016;Provider=SQLNCLI11.1;Integrated Security=SSPI;", False),
                                          ("InboundFolder", 18, "C:\\SSIS2016Cookbook\\Inbound", False), ("ArchiveFolder", 18, "C:\\SSIS2016Cookbook\\Archive", False),
                                          ("SmtpPassword", 18, "", True)]),
        "Environments.sql": ENV_SQL,
    }
    pkgs = [("StgCustomers.dtsx", True), ("LoadProducts.dtsx", False), ("ArchiveFiles.dtsx", False), ("ValidateFiles.dtsx", True), ("Master.dtsx", True),
            ("DimCustomerScd.dtsx", True), ("ExportSales.dtsx", True), ("Legacy2012.dtsx", True), ("NotifyLoad.dtsx", True)]
    files["SSISCookbook.dtproj"] = dtproj("SSISCookbook", pkgs, ["cmgr_DW", "cmgr_Source"])

    # ---- StgCustomers: truncate, plain copy, merge (splits into three registry components)
    dfref = "Package\\Copy Customers to Staging"
    cols = [("CustomerID", "i4", 0), ("CompanyName", "wstr", 128), ("City", "wstr", 30)]
    src = Comp(dfref, "Customer", "Microsoft.OLEDBSource", "OLE DB Source", p={"OpenRowset": "[Customer]", "AccessMode": 0},
               conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_Source]", src_id), outputs=[{"name": "OLE DB Source Output", "cols": cols, "ext": cols}])
    dst = Comp(dfref, "StgCustomer", "Microsoft.OLEDBDestination", "OLE DB Destination", p={"OpenRowset": "[StgCustomer]", "AccessMode": 3, "FastLoadOptions": "TABLOCK"},
               conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
               inputs=[{"name": "OLE DB Destination Input", "cols": [(c, src.col("OLE DB Source Output", c), t, ln, {}, d) for (c, t, ln), d in
                                                                     zip(cols, ["CustomerKey", "CompanyName", "City"])],
                        "ext": [("CustomerKey", "i4", 0), ("CompanyName", "wstr", 128), ("City", "wstr", 30), ("LoadDate", "dbTimeStamp", 0)]}])
    t = [sql_task("Package\\Truncate StgCustomer", "Truncate StgCustomer", dw_id, "DELETE FROM StgCustomer"),
         dataflow(dfref, "Copy Customers to Staging", [src.xml(), dst.xml()], [("OLE DB Source Output", src.out_ref("OLE DB Source Output"), dst.in_ref("OLE DB Destination Input"))]),
         sql_task("Package\\Merge DimCustomer", "Merge DimCustomer", dw_id,
                  "INSERT INTO DimCustomer (CustomerKey, CompanyName, City)\nSELECT s.CustomerKey, s.CompanyName, s.City FROM StgCustomer s\n"
                  "WHERE NOT EXISTS (SELECT 1 FROM DimCustomer d WHERE d.CustomerKey = s.CustomerKey)\nGO\n"
                  "UPDATE DimCustomer SET City = (SELECT s.City FROM StgCustomer s WHERE s.CustomerKey = DimCustomer.CustomerKey)\n"
                  "WHERE EXISTS (SELECT 1 FROM StgCustomer s WHERE s.CustomerKey = DimCustomer.CustomerKey AND s.City <> DimCustomer.City)")]
    files["StgCustomers.dtsx"] = package("StgCustomers", t, [Con(t[0].ref, t[1].ref), Con(t[1].ref, t[2].ref, n=1)])

    # ---- LoadProducts: flat file -> derived -> conversion -> split -> lookup -> destination, merge join, union, aggregate, sort, multicast, row count
    dfref = "Package\\Load Products"
    ffcols = [("ProductNumber", 129, 25), ("Name", 129, 50), ("Color", 129, 15), ("ListPrice", 129, 20), ("CategoryCode", 129, 10), ("SellStartDate", 129, 20)]
    cms = [flat_cm("ProductsFile", "C:\\SSIS2016Cookbook\\Files\\Products.csv", ffcols),
           flat_cm("RejectsFile", "C:\\SSIS2016Cookbook\\Files\\ProductRejects.csv", [("ProductNumber", 129, 25), ("Name", 129, 50), ("Reason", 129, 100)])]
    ff = Comp(dfref, "Products File", "Microsoft.FlatFileSource", "Flat File Source", p={"RetainNulls": False},
              conn=("FlatFileConnection", "Package.ConnectionManagers[ProductsFile]", gid("cm", "ProductsFile")),
              outputs=[{"name": "Flat File Source Output", "cols": [(c, "str", w) for c, _, w in ffcols], "ext": [(c, "str", w) for c, _, w in ffcols]},
                       {"name": "Flat File Source Error Output", "error": True, "cols": [("Flat File Source Error Output Column", "text", 0)]}])
    fo = "Flat File Source Output"
    dc = Comp(dfref, "Clean Columns", "Microsoft.DerivedColumn", "Derived Column",
              inputs=[{"name": "Derived Column Input", "cols": [("Name", ff.col(fo, "Name"), "str", 50, {"Expression": f"TRIM(#{{{ff.col(fo, 'Name')}}})", "FriendlyExpression": "TRIM(Name)"})]}],
              outputs=[{"name": "Derived Column Output", "sync": "Derived Column Input", "cols": [
                  ("ColorClean", "wstr", 15, {"Expression": f'ISNULL(#{{{ff.col(fo, "Color")}}}) || TRIM(#{{{ff.col(fo, "Color")}}}) == "" ? "N/A" : UPPER(LEFT(TRIM(#{{{ff.col(fo, "Color")}}}),1)) + LOWER(SUBSTRING(TRIM(#{{{ff.col(fo, "Color")}}}),2,14))',
                                              "FriendlyExpression": 'ISNULL(Color) || TRIM(Color) == "" ? "N/A" : UPPER(LEFT(TRIM(Color),1)) + LOWER(SUBSTRING(TRIM(Color),2,14))'}),
                  ("LoadDate", "dbTimeStamp", 0, {"Expression": "@[System::StartTime]", "FriendlyExpression": "@[System::StartTime]"}),
                  ("BatchId", "i4", 0, {"Expression": "@[$Package::BatchId]", "FriendlyExpression": "@[$Package::BatchId]"})]},
                  {"name": "Derived Column Error Output", "error": True, "sync": "Derived Column Input"}])
    do = "Derived Column Output"
    cv = Comp(dfref, "Convert Types", "Microsoft.DataConvert", "Data Conversion",
              inputs=[{"name": "Data Conversion Input", "cols": [("ListPrice", ff.col(fo, "ListPrice"), "str", 20), ("SellStartDate", ff.col(fo, "SellStartDate"), "str", 20)]}],
              outputs=[{"name": "Data Conversion Output", "sync": "Data Conversion Input", "cols": [
                  ("ListPriceNum", "numeric", 0, {"SourceInputColumnLineageID": f"#{{{ff.col(fo, 'ListPrice')}}}", "_precision": 19, "_scale": 4}),
                  ("SellStart", "dbDate", 0, {"SourceInputColumnLineageID": f"#{{{ff.col(fo, 'SellStartDate')}}}"})]}])
    co = "Data Conversion Output"
    sp = Comp(dfref, "Valid Price", "Microsoft.ConditionalSplit", "Conditional Split",
              inputs=[{"name": "Conditional Split Input", "cols": [("ListPriceNum", cv.col(co, "ListPriceNum"), "numeric", 0)]}],
              outputs=[{"name": "Priced", "sync": "Conditional Split Input", "excl": 1,
                        "props": {"Expression": f"#{{{cv.col(co, 'ListPriceNum')}}} > 0", "FriendlyExpression": "ListPriceNum > 0", "EvaluationOrder": 0}},
                       {"name": "No Price", "sync": "Conditional Split Input", "excl": 1, "props": {"IsDefaultOut": "true"}},
                       {"name": "Conditional Split Error Output", "error": True, "sync": "Conditional Split Input"}])
    lk = Comp(dfref, "Lookup Category", "Microsoft.Lookup", "Lookup",
              p={"SqlCommand": "SELECT CategoryCode, ProductCategoryKey FROM DimProductCategory", "ConnectionType": 0, "CacheType": 0, "NoMatchBehavior": 1},
              conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
              inputs=[{"name": "Lookup Input", "cols": [("CategoryCode", ff.col(fo, "CategoryCode"), "str", 10, {"JoinToReferenceColumn": "CategoryCode"})]}],
              outputs=[{"name": "Lookup Match Output", "sync": "Lookup Input", "excl": 1, "cols": [("ProductCategoryKey", "i4", 0, {"CopyFromReferenceColumn": "ProductCategoryKey"})]},
                       {"name": "Lookup No Match Output", "sync": "Lookup Input", "excl": 1},
                       {"name": "Lookup Error Output", "error": True, "sync": "Lookup Input", "excl": 1}])
    rc = Comp(dfref, "Count Loaded", "Microsoft.RowCount", "Row Count", p={"VariableName": "User::RowsLoaded"},
              inputs=[{"name": "Row Count Input 1"}], outputs=[{"name": "Row Count Output 1", "sync": "Row Count Input 1"}])
    pdst_cols = [("ProductNumber", "str", 25, "ProductAlternateKey"), ("Name", "str", 50, "EnglishProductName"), ("ColorClean", "wstr", 15, "Color"),
                 ("ListPriceNum", "numeric", 0, "ListPrice"), ("SellStart", "dbDate", 0, "StartDate"), ("ProductCategoryKey", "i4", 0, "ProductCategoryKey"),
                 ("LoadDate", "dbTimeStamp", 0, "LoadDate"), ("BatchId", "i4", 0, "BatchId")]
    lineage = {"ProductNumber": ff.col(fo, "ProductNumber"), "Name": ff.col(fo, "Name"), "ColorClean": dc.col(do, "ColorClean"), "ListPriceNum": cv.col(co, "ListPriceNum"),
               "SellStart": cv.col(co, "SellStart"), "ProductCategoryKey": lk.col("Lookup Match Output", "ProductCategoryKey"), "LoadDate": dc.col(do, "LoadDate"),
               "BatchId": dc.col(do, "BatchId")}
    pd_ = Comp(dfref, "DimProduct", "Microsoft.OLEDBDestination", "OLE DB Destination", p={"OpenRowset": "[DimProduct]", "AccessMode": 3},
               conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
               inputs=[{"name": "OLE DB Destination Input", "cols": [(c, lineage[c], t, ln, {}, e) for c, t, ln, e in pdst_cols], "ext": [(e, t, ln) for c, t, ln, e in pdst_cols]}])
    # rejects: no price + no category -> union -> derived reason -> flat file
    un = Comp(dfref, "All Rejects", "Microsoft.UnionAll", "Union All",
              inputs=[{"name": "Union All Input 1", "cols": [("ProductNumber", ff.col(fo, "ProductNumber"), "str", 25, {"OutputColumnLineageID": "#{" + f"{dfref}\\All Rejects.Outputs[Union All Output 1].Columns[ProductNumber]" + "}"}),
                                                            ("Name", ff.col(fo, "Name"), "str", 50, {"OutputColumnLineageID": "#{" + f"{dfref}\\All Rejects.Outputs[Union All Output 1].Columns[Name]" + "}"})]},
                      {"name": "Union All Input 2", "cols": [("ProductNumber", ff.col(fo, "ProductNumber"), "str", 25, {"OutputColumnLineageID": "#{" + f"{dfref}\\All Rejects.Outputs[Union All Output 1].Columns[ProductNumber]" + "}"}),
                                                            ("Name", ff.col(fo, "Name"), "str", 50, {"OutputColumnLineageID": "#{" + f"{dfref}\\All Rejects.Outputs[Union All Output 1].Columns[Name]" + "}"})]}],
              outputs=[{"name": "Union All Output 1", "cols": [("ProductNumber", "str", 25), ("Name", "str", 50)]}])
    rs = Comp(dfref, "Reject Reason", "Microsoft.DerivedColumn", "Derived Column", inputs=[{"name": "Derived Column Input"}],
              outputs=[{"name": "Derived Column Output", "sync": "Derived Column Input", "cols": [
                  ("Reason", "wstr", 100, {"Expression": '"no list price or unknown category"', "FriendlyExpression": '"no list price or unknown category"'})]}])
    rf = Comp(dfref, "Rejects File", "Microsoft.FlatFileDestination", "Flat File Destination", p={"Overwrite": True},
              conn=("FlatFileConnection", "Package.ConnectionManagers[RejectsFile]", gid("cm", "RejectsFile")),
              inputs=[{"name": "Flat File Destination Input", "cols": [
                  ("ProductNumber", un.col("Union All Output 1", "ProductNumber"), "str", 25, {}, "ProductNumber"),
                  ("Name", un.col("Union All Output 1", "Name"), "str", 50, {}, "Name"),
                  ("Reason", rs.col("Derived Column Output", "Reason"), "wstr", 100, {}, "Reason")],
                  "ext": [("ProductNumber", "str", 25), ("Name", "str", 50), ("Reason", "str", 100)]}])
    comps = [ff, dc, cv, sp, lk, rc, pd_, un, rs, rf]
    paths = [("p1", ff.out_ref(fo), dc.in_ref("Derived Column Input")), ("p2", dc.out_ref(do), cv.in_ref("Data Conversion Input")),
             ("p3", cv.out_ref(co), sp.in_ref("Conditional Split Input")), ("Priced", sp.out_ref("Priced"), lk.in_ref("Lookup Input")),
             ("Lookup Match Output", lk.out_ref("Lookup Match Output"), rc.in_ref("Row Count Input 1")), ("p5", rc.out_ref("Row Count Output 1"), pd_.in_ref("OLE DB Destination Input")),
             ("No Price", sp.out_ref("No Price"), un.in_ref("Union All Input 1")), ("Lookup No Match Output", lk.out_ref("Lookup No Match Output"), un.in_ref("Union All Input 2")),
             ("p8", un.out_ref("Union All Output 1"), rs.in_ref("Derived Column Input")), ("p9", rs.out_ref("Derived Column Output"), rf.in_ref("Flat File Destination Input"))]
    load = dataflow(dfref, "Load Products", [c.xml() for c in comps], paths)
    # second data flow: category sales summary (merge join, aggregate, sort, multicast)
    d2 = "Package\\Summarize Categories"
    pcols = [("ProductCategoryKey", "i4", 0), ("ListPrice", "numeric", 0)]
    s1 = Comp(d2, "Products", "Microsoft.OLEDBSource", "OLE DB Source", p={"SqlCommand": "SELECT ProductCategoryKey, ListPrice FROM DimProduct ORDER BY ProductCategoryKey", "AccessMode": 2},
              conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id), outputs=[{"name": "OLE DB Source Output", "cols": pcols, "ext": pcols}])
    ccols = [("ProductCategoryKey", "i4", 0), ("CategoryName", "wstr", 50)]
    s2 = Comp(d2, "Categories", "Microsoft.OLEDBSource", "OLE DB Source", p={"SqlCommand": "SELECT ProductCategoryKey, CategoryName FROM DimProductCategory ORDER BY ProductCategoryKey", "AccessMode": 2},
              conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id), outputs=[{"name": "OLE DB Source Output", "cols": ccols, "ext": ccols}])
    o = "OLE DB Source Output"
    mj = Comp(d2, "Join Categories", "Microsoft.MergeJoin", "Merge Join", p={"JoinType": 2, "NumKeyColumns": 1, "TreatNullsAsEqual": True},
              inputs=[{"name": "Merge Join Left Input", "cols": [("ProductCategoryKey", s1.col(o, "ProductCategoryKey"), "i4", 0, {"_sort": 1}), ("ListPrice", s1.col(o, "ListPrice"), "numeric", 0)]},
                      {"name": "Merge Join Right Input", "cols": [("ProductCategoryKey", s2.col(o, "ProductCategoryKey"), "i4", 0, {"_sort": 1}), ("CategoryName", s2.col(o, "CategoryName"), "wstr", 50)]}],
              outputs=[{"name": "Merge Join Output", "cols": [
                  ("CategoryName", "wstr", 50, {"InputColumnID": "#{" + mj_in(d2, "Right", "CategoryName") + "}"}),
                  ("ListPrice", "numeric", 0, {"InputColumnID": "#{" + mj_in(d2, "Left", "ListPrice") + "}"})]}])
    mo = "Merge Join Output"
    ag = Comp(d2, "Per Category", "Microsoft.Aggregate", "Aggregate",
              inputs=[{"name": "Aggregate Input 1", "cols": [("CategoryName", mj.col(mo, "CategoryName"), "wstr", 50), ("ListPrice", mj.col(mo, "ListPrice"), "numeric", 0)]}],
              outputs=[{"name": "Aggregate Output 1", "cols": [
                  ("CategoryName", "wstr", 50, {"AggregationType": 0, "AggregationColumnId": "#{" + f"{d2}\\Per Category.Inputs[Aggregate Input 1].Columns[CategoryName]" + "}"}),
                  ("Products", "i8", 0, {"AggregationType": 2}),
                  ("AvgPrice", "numeric", 0, {"AggregationType": 5, "AggregationColumnId": "#{" + f"{d2}\\Per Category.Inputs[Aggregate Input 1].Columns[ListPrice]" + "}"}),
                  ("MaxPrice", "numeric", 0, {"AggregationType": 7, "AggregationColumnId": "#{" + f"{d2}\\Per Category.Inputs[Aggregate Input 1].Columns[ListPrice]" + "}"})]}])
    ao = "Aggregate Output 1"
    so = Comp(d2, "Sort by Products", "Microsoft.Sort", "Sort", p={"EliminateDuplicates": False},
              inputs=[{"name": "Sort Input", "cols": [("CategoryName", ag.col(ao, "CategoryName"), "wstr", 50, {"NewSortKeyPosition": 2}),
                                                     ("Products", ag.col(ao, "Products"), "i8", 0, {"NewSortKeyPosition": -1}),
                                                     ("AvgPrice", ag.col(ao, "AvgPrice"), "numeric", 0), ("MaxPrice", ag.col(ao, "MaxPrice"), "numeric", 0)]}],
              outputs=[{"name": "Sort Output", "cols": [(c, t, ln, {"SortColumnId": "#{" + f"{d2}\\Sort by Products.Inputs[Sort Input].Columns[{c}]" + "}"})
                                                         for c, t, ln in [("CategoryName", "wstr", 50), ("Products", "i8", 0), ("AvgPrice", "numeric", 0), ("MaxPrice", "numeric", 0)]]}])
    mc = Comp(d2, "Fan Out", "Microsoft.Multicast", "Multicast", inputs=[{"name": "Multicast Input 1"}],
              outputs=[{"name": "Multicast Output 1", "sync": "Multicast Input 1"}, {"name": "Multicast Output 2", "sync": "Multicast Input 1"}])
    sumcols = [("CategoryName", "wstr", 50), ("Products", "i8", 0), ("AvgPrice", "numeric", 0), ("MaxPrice", "numeric", 0)]
    t1 = Comp(d2, "CategorySummary", "Microsoft.OLEDBDestination", "OLE DB Destination", p={"OpenRowset": "[CategorySummary]", "AccessMode": 3},
              conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
              inputs=[{"name": "OLE DB Destination Input", "cols": [(c, so.col("Sort Output", c), t, ln, {}, c) for c, t, ln in sumcols], "ext": sumcols}])
    cnt = Comp(d2, "Count Categories", "Microsoft.RowCount", "Row Count", p={"VariableName": "User::CategoryCount"},
               inputs=[{"name": "Row Count Input 1"}], outputs=[{"name": "Row Count Output 1", "sync": "Row Count Input 1"}])
    comps2 = [s1, s2, mj, ag, so, mc, t1, cnt]
    paths2 = [("a", s1.out_ref(o), mj.in_ref("Merge Join Left Input")), ("b", s2.out_ref(o), mj.in_ref("Merge Join Right Input")),
              ("c", mj.out_ref(mo), ag.in_ref("Aggregate Input 1")), ("d", ag.out_ref(ao), so.in_ref("Sort Input")), ("e", so.out_ref("Sort Output"), mc.in_ref("Multicast Input 1")),
              ("f", mc.out_ref("Multicast Output 1"), t1.in_ref("OLE DB Destination Input")), ("g", mc.out_ref("Multicast Output 2"), cnt.in_ref("Row Count Input 1"))]
    summ = dataflow(d2, "Summarize Categories", [c.xml() for c in comps2], paths2)
    log = sql_task("Package\\Log Row Counts", "Log Row Counts", dw_id, "INSERT INTO EtlLog (BatchId, Step, RowsAffected) VALUES (?, 'LoadProducts', ?)",
                   params=[("0", "$Package::BatchId", "Input", 3), ("1", "User::RowsLoaded", "Input", 3)])
    files["LoadProducts.dtsx"] = package("LoadProducts", [load, summ, log], [Con(load.ref, summ.ref), Con(summ.ref, log.ref, n=1)], cms=cms,
                                         params=[("BatchId", 3, 0)], variables=[("RowsLoaded", 3, 0), ("CategoryCount", 3, 0)])

    # ---- ArchiveFiles: Foreach file loop, File System move, For Loop, expression constraint, connection expression
    arch_cm = conmgr("ArchiveFolder", "FILE", "C:\\SSIS2016Cookbook\\Archive", expr="@[$Project::ArchiveFolder]", inner_attrs='\n      DTS:FileUsageType="2"')
    fe_ref = "Package\\For Each Inbound File"
    move = Exe(f"{fe_ref}\\Move to Archive", "Move to Archive", "Microsoft.FileSystemTask", "File System Task",
               data='        <FileSystemData\n          TaskOperationType="MoveFile"\n          TaskSourcePath="User::CurrentFile"\n          TaskIsSourceVariable="True"\n'
                    f'          TaskDestinationPath={a(gid("cm", "ArchiveFolder"))}\n          TaskOverwriteDestFile="True" />')
    count = expr_task(f"{fe_ref}\\Count File", "Count File", "@[User::FileCount] = @[User::FileCount] + 1")
    enum = (f'  <DTS:ForEachEnumerator\n    DTS:CreationName="Microsoft.ForEachFileEnumerator"\n    DTS:DTSID={a(gid("enum", fe_ref))}\n    DTS:ObjectName={a(gid("enum", fe_ref))}>\n'
            f'    <DTS:PropertyExpression\n      DTS:Name="Directory">@[$Project::InboundFolder]</DTS:PropertyExpression>\n    <DTS:ObjectData>\n      <ForEachFileEnumeratorProperties>\n'
            f'        <FEFEProperty\n          Folder="C:\\SSIS2016Cookbook\\Inbound" />\n        <FEFEProperty\n          FileSpec="*.csv" />\n        <FEFEProperty\n          FileNameRetrievalType="0" />\n'
            f'        <FEFEProperty\n          Recurse="0" />\n      </ForEachFileEnumeratorProperties>\n    </DTS:ObjectData>\n  </DTS:ForEachEnumerator>\n')
    enum = "\n".join("    " + ln for ln in enum.splitlines()) + "\n"
    maps = (f'    <DTS:ForEachVariableMappings>\n      <DTS:ForEachVariableMapping\n        DTS:CreationName=""\n        DTS:DTSID={a(gid("map", fe_ref))}\n'
            f'        DTS:ObjectName={a(gid("map", fe_ref))}\n        DTS:ValueIndex="0"\n        DTS:VariableName="User::CurrentFile" />\n    </DTS:ForEachVariableMappings>\n')
    fe = Exe(fe_ref, "For Each Inbound File", "STOCK:FOREACHLOOP", "Foreach Loop Container", children=[count, move], constraints=[Con(count.ref, move.ref)],
             extra_pre=enum, extra_post=maps)
    loop_ref = "Package\\Keep Three Days"
    purge = sql_task(f"{loop_ref}\\Purge Log Day", "Purge Log Day", dw_id, "DELETE FROM EtlLog WHERE DaysOld = ?", params=[("0", "User::Day", "Input", 3)])
    loop = Exe(loop_ref, "Keep Three Days", "STOCK:FORLOOP", "For Loop Container", children=[purge],
               attrs={"AssignExpression": "@Day = @Day + 1", "EvalExpression": "@Day <= 3", "InitExpression": "@Day = 1", "MaxConcurrent": "1"})
    report = sql_task("Package\\Record Archive", "Record Archive", dw_id, "INSERT INTO EtlLog (BatchId, Step, RowsAffected) VALUES (0, 'ArchiveFiles', ?)",
                      params=[("0", "User::FileCount", "Input", 3)])
    files["ArchiveFiles.dtsx"] = package("ArchiveFiles", [fe, loop, report],
                                         [Con(fe.ref, loop.ref), Con(loop.ref, report.ref, eval_op=3, expr="@[User::FileCount] > 0", n=1)],
                                         cms=[arch_cm], variables=[("CurrentFile", 8, ""), ("FileCount", 3, 0), ("Day", 3, 0)])

    # ---- ValidateFiles: Script Task (C#) kept as a step, Send Mail on failure, OnError handler
    smtp = conmgr("SMTP", "SMTP", "SmtpServer=mail.example.com;UseWindowsAuthentication=False;EnableSsl=False;")
    smtp = smtp.replace('    <DTS:ConnectionManager\n      DTS:ConnectionString="SmtpServer=mail.example.com;UseWindowsAuthentication=False;EnableSsl=False;" />',
                        '    <SmtpConnectionManager\n      ConnectionString="SmtpServer=mail.example.com;UseWindowsAuthentication=False;EnableSsl=False;" />')
    script = Exe("Package\\Check File Header", "Check File Header", "Microsoft.ScriptTask", "Script Task",
                 data='        <ScriptProject\n          Name="ST_5f1d9a3c2b7e4f0a8c6d1e2f3a4b5c6d"\n          VSTAMajorVersion="15"\n          VSTAMinorVersion="0"\n'
                      '          Language="CSharp"\n          ReadOnlyVariables="User::FilePath"\n          ReadWriteVariables="User::HeaderOk">\n'
                      '          <ProjectItem\n            Name="ScriptMain.cs"\n            Encoding="UTF8"><![CDATA[using System;\nusing System.IO;\nusing Microsoft.SqlServer.Dts.Runtime;\n\n'
                      'namespace ST_5f1d9a3c2b7e4f0a8c6d1e2f3a4b5c6d\n{\n    [Microsoft.SqlServer.Dts.Tasks.ScriptTask.SSISScriptTaskEntryPointAttribute]\n'
                      '    public partial class ScriptMain : Microsoft.SqlServer.Dts.Tasks.ScriptTask.VSTARTScriptObjectModelBase\n    {\n        public void Main()\n        {\n'
                      '            string path = Dts.Variables["User::FilePath"].Value.ToString();\n            string header = File.ReadLines(path).First();\n'
                      '            bool ok = header == "ProductNumber,Name,Color,ListPrice,CategoryCode,SellStartDate";\n            Dts.Variables["User::HeaderOk"].Value = ok;\n'
                      '            Dts.TaskResult = ok ? (int)ScriptResults.Success : (int)ScriptResults.Failure;\n        }\n    }\n}\n]]></ProjectItem>\n        </ScriptProject>')
    mail = Exe("Package\\Mail Operator", "Mail Operator", "Microsoft.SendMailTask", "Send Mail Task",
               exprs={"Subject": '"File check failed at " + (DT_WSTR, 30) @[System::StartTime]'},
               data=f'        <SendMailTask:SendMailTaskData\n          SendMailTask:SMTPServer={a(gid("cm", "SMTP"))}\n          SendMailTask:From="etl@example.com"\n'
                    '          SendMailTask:To="dataops@example.com"\n          SendMailTask:Subject="File check failed"\n          SendMailTask:Priority="High"\n'
                    '          SendMailTask:MessageSource="The inbound product file failed its header check." xmlns:SendMailTask="www.microsoft.com/sqlserver/dts/tasks/sendmailtask" />')
    on_err = Handler("OnError", [sql_task("Package.EventHandlers[OnError]\\Log Error", "Log Error", dw_id,
                                          "INSERT INTO EtlError (Source, Message) VALUES (?, ?)",
                                          params=[("0", "System::SourceName", "Input", 130), ("1", "System::ErrorDescription", "Input", 130)])])
    files["ValidateFiles.dtsx"] = package("ValidateFiles", [script, mail], [Con(script.ref, mail.ref, value=1)], cms=[smtp],
                                          variables=[("FilePath", 8, "C:\\SSIS2016Cookbook\\Inbound\\Products.csv"), ("HeaderOk", 11, "False")], handlers=[on_err])

    # ---- Master: Execute Package with parameter assignment, FTP receive, Execute Process
    ftp_cm = conmgr("Vendor FTP", "FTP", "ftp.example.com:21",
                    inner_extra='      <DTS:FtpConnection\n        DTS:ServerName="ftp.example.com"\n        DTS:ServerUserName="vendor_etl">\n'
                                '        <DTS:Property\n          DTS:Name="ServerPassword"\n          Sensitive="1"\n          Encrypted="1">AQAAANCMnd8BFdERjHoAwE</DTS:Property>\n'
                                '      </DTS:FtpConnection>\n')
    inbound_cm = conmgr("Inbound", "FILE", "C:\\SSIS2016Cookbook\\Inbound", expr="@[$Project::InboundFolder]", inner_attrs='\n      DTS:FileUsageType="2"')
    get = Exe("Package\\Get Vendor Files", "Get Vendor Files", "Microsoft.FtpTask", "FTP Task",
              data=f'        <FtpData\n          ConnectionName={a(gid("cm", "Vendor FTP"))}\n          TaskOperationType="Receive"\n          TaskLocalPath="Inbound"\n'
                   '          TaskRemotePath="/outbound/Products*.csv"\n          TaskOverwriteDest="True" />')
    batch = expr_task("Package\\New Batch Id", "New Batch Id", "@[User::BatchId] = (DT_I4)(YEAR(GETDATE()) * 10000 + MONTH(GETDATE()) * 100 + DAY(GETDATE()))")
    ep1 = Exe("Package\\Run LoadProducts", "Run LoadProducts", "Microsoft.ExecutePackageTask", "Execute Package Task",
              data='        <ExecutePackageTask>\n          <UseProjectReference>True</UseProjectReference>\n          <PackageName>LoadProducts.dtsx</PackageName>\n'
                   '          <ParameterAssignment>\n            <ParameterName>BatchId</ParameterName>\n            <BindedVariableOrParameterName>User::BatchId</BindedVariableOrParameterName>\n'
                   '          </ParameterAssignment>\n        </ExecutePackageTask>')
    ep2 = Exe("Package\\Run ArchiveFiles", "Run ArchiveFiles", "Microsoft.ExecutePackageTask", "Execute Package Task",
              data='        <ExecutePackageTask>\n          <UseProjectReference>True</UseProjectReference>\n          <PackageName>ArchiveFiles.dtsx</PackageName>\n        </ExecutePackageTask>')
    zipit = Exe("Package\\Compress Archive", "Compress Archive", "Microsoft.ExecuteProcess", "Execute Process Task", attrs={"Disabled": "True"},
                data='        <ExecuteProcessData\n          Executable="C:\\Program Files\\7-Zip\\7z.exe"\n          Arguments="a archive.7z *.csv"\n          WorkingDirectory="C:\\SSIS2016Cookbook\\Archive" />')
    files["Master.dtsx"] = package("Master", [get, batch, ep1, ep2, zipit],
                                   [Con(get.ref, batch.ref), Con(batch.ref, ep1.ref, n=1), Con(ep1.ref, ep2.ref, n=2), Con(ep2.ref, zipit.ref, n=3)],
                                   cms=[ftp_cm, inbound_cm], variables=[("BatchId", 3, 0)])

    # ---- DimCustomerScd: SCD with changing and historical attributes, OLE DB Command
    d3 = "Package\\Load DimCustomer SCD"
    scols = [("CustomerKey", "i4", 0), ("CompanyName", "wstr", 128), ("City", "wstr", 30)]
    s3 = Comp(d3, "StgCustomer", "Microsoft.OLEDBSource", "OLE DB Source", p={"OpenRowset": "[StgCustomer]", "AccessMode": 0},
              conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id), outputs=[{"name": "OLE DB Source Output", "cols": scols, "ext": scols}])
    o = "OLE DB Source Output"
    scd = Comp(d3, "Slowly Changing Dimension", "Microsoft.SCD", "Slowly Changing Dimension",
               p={"SqlCommand": "SELECT [CustomerKey], [CompanyName], [City], [EndDate] FROM [DimCustomerHistory]", "CurrentRowWhere": "[EndDate] IS NULL",
                  "UpdateChangingAttributeHistory": False, "FailOnFixedAttributeChange": True, "EnableInferredMember": False},
               conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
               inputs=[{"name": "Slowly Changing Dimension Input", "cols": [
                   ("CustomerKey", s3.col(o, "CustomerKey"), "i4", 0, {"ColumnType": 1}, "CustomerKey"),
                   ("CompanyName", s3.col(o, "CompanyName"), "wstr", 128, {"ColumnType": 2}, "CompanyName"),
                   ("City", s3.col(o, "City"), "wstr", 30, {"ColumnType": 3}, "City")],
                   "ext": [("CustomerKey", "i4", 0), ("CompanyName", "wstr", 128), ("City", "wstr", 30)]}],
               outputs=[{"name": n, "sync": "Slowly Changing Dimension Input"} for n in ("Unchanged Output", "New Output", "Fixed Attribute Output",
                                                                                        "Changing Attribute Updates Output", "Historical Attribute Inserts Output",
                                                                                        "Inferred Member Updates Output")])
    newd = Comp(d3, "Insert New", "Microsoft.OLEDBDestination", "OLE DB Destination", p={"OpenRowset": "[DimCustomerHistory]", "AccessMode": 3},
                conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
                inputs=[{"name": "OLE DB Destination Input", "cols": [(c, s3.col(o, c), t, ln, {}, c) for c, t, ln in scols], "ext": scols}])
    upd = Comp(d3, "Update Changing", "Microsoft.OLEDBCommand", "OLE DB Command",
               p={"SqlCommand": "UPDATE [DimCustomerHistory] SET [CompanyName] = ? WHERE [CustomerKey] = ? AND [EndDate] IS NULL"},
               conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
               inputs=[{"name": "OLE DB Command Input", "cols": [("CompanyName", s3.col(o, "CompanyName"), "wstr", 128, {}, "Param_0"),
                                                                 ("CustomerKey", s3.col(o, "CustomerKey"), "i4", 0, {}, "Param_1")],
                        "ext": [("Param_0", "wstr", 128), ("Param_1", "i4", 0)]}],
               outputs=[{"name": "OLE DB Command Output", "sync": "OLE DB Command Input"}])
    expire = Comp(d3, "Expire Current", "Microsoft.OLEDBCommand", "OLE DB Command",
                  p={"SqlCommand": "UPDATE [DimCustomerHistory] SET [EndDate] = CURRENT_TIMESTAMP WHERE [CustomerKey] = ? AND [EndDate] IS NULL"},
                  conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
                  inputs=[{"name": "OLE DB Command Input", "cols": [("CustomerKey", s3.col(o, "CustomerKey"), "i4", 0, {}, "Param_0")], "ext": [("Param_0", "i4", 0)]}],
                  outputs=[{"name": "OLE DB Command Output", "sync": "OLE DB Command Input"}])
    hist = Comp(d3, "Insert History", "Microsoft.OLEDBDestination", "OLE DB Destination", p={"OpenRowset": "[DimCustomerHistory]", "AccessMode": 3},
                conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
                inputs=[{"name": "OLE DB Destination Input", "cols": [(c, s3.col(o, c), t, ln, {}, c) for c, t, ln in scols], "ext": scols}])
    comps3 = [s3, scd, newd, upd, expire, hist]
    paths3 = [("a", s3.out_ref(o), scd.in_ref("Slowly Changing Dimension Input")), ("New Output", scd.out_ref("New Output"), newd.in_ref("OLE DB Destination Input")),
              ("Changing Attribute Updates Output", scd.out_ref("Changing Attribute Updates Output"), upd.in_ref("OLE DB Command Input")),
              ("Historical Attribute Inserts Output", scd.out_ref("Historical Attribute Inserts Output"), expire.in_ref("OLE DB Command Input")),
              ("b", expire.out_ref("OLE DB Command Output"), hist.in_ref("OLE DB Destination Input"))]
    files["DimCustomerScd.dtsx"] = package("DimCustomerScd", [dataflow(d3, "Load DimCustomer SCD", [c.xml() for c in comps3], paths3)])

    # ---- ExportSales: Excel destination, ADO.NET source, a Pivot (not translated)
    d4 = "Package\\Export Category Summary"
    ado = Comp(d4, "Summary", "Microsoft.ManagedComponentHost", "ADO NET Source",
               p={"UserComponentTypeName": "Microsoft.DataReaderSourceAdapter", "SqlCommand": "SELECT CategoryName, Products, AvgPrice FROM CategorySummary", "AccessMode": 2},
               conn=("IDbConnection", "Package.ConnectionManagers[DW ADO.NET]", gid("cm", "DW ADO.NET")),
               outputs=[{"name": "ADO NET Source Output", "cols": [("CategoryName", "wstr", 50), ("Products", "i8", 0), ("AvgPrice", "numeric", 0)],
                         "ext": [("CategoryName", "wstr", 50), ("Products", "i8", 0), ("AvgPrice", "numeric", 0)]}])
    xl = Comp(d4, "Summary Sheet", "Microsoft.ExcelDestination", "Excel Destination", p={"OpenRowset": "Summary$", "AccessMode": 0},
              conn=("OleDbConnection", "Package.ConnectionManagers[Report Workbook]", gid("cm", "Report Workbook")),
              inputs=[{"name": "Excel Destination Input", "cols": [(c, ado.col("ADO NET Source Output", c), t, ln, {}, c) for c, t, ln in
                                                                   [("CategoryName", "wstr", 50), ("Products", "i8", 0), ("AvgPrice", "numeric", 0)]],
                       "ext": [("CategoryName", "wstr", 50), ("Products", "r8", 0), ("AvgPrice", "r8", 0)]}])
    exp1 = dataflow(d4, "Export Category Summary", [ado.xml(), xl.xml()], [("a", ado.out_ref("ADO NET Source Output"), xl.in_ref("Excel Destination Input"))])
    d5 = "Package\\Pivot Monthly Sales"
    mcols = [("CategoryName", "wstr", 50), ("SalesMonth", "wstr", 3), ("Amount", "numeric", 0)]
    s5 = Comp(d5, "Monthly", "Microsoft.OLEDBSource", "OLE DB Source", p={"SqlCommand": "SELECT CategoryName, SalesMonth, Amount FROM MonthlySales", "AccessMode": 2},
              conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
              outputs=[{"name": "OLE DB Source Output", "cols": mcols, "ext": mcols}])
    # PivotUsage: 1 set key, 2 pivot key, 3 pivot value; each pivoted output names its PivotKeyValue and SourceColumn (the value column's lineage)
    so5 = "OLE DB Source Output"
    pv = Comp(d5, "Pivot", "Microsoft.Pivot", "Pivot", p={"PassThroughUnmatchedPivotKeys": False},
              inputs=[{"name": "Pivot Default Input", "cols": [(c, s5.col(so5, c), t, ln, {"PivotUsage": u}) for (c, t, ln), u in zip(mcols, (1, 2, 3))]}],
              outputs=[{"name": "Pivot Default Output", "cols": [
                  ("CategoryName", "wstr", 50, {"SourceColumn": "#{" + s5.col(so5, "CategoryName") + "}"}),
                  ("Jan", "numeric", 0, {"PivotKeyValue": "Jan", "SourceColumn": "#{" + s5.col(so5, "Amount") + "}"}),
                  ("Feb", "numeric", 0, {"PivotKeyValue": "Feb", "SourceColumn": "#{" + s5.col(so5, "Amount") + "}"})]}])
    exp2 = dataflow(d5, "Pivot Monthly Sales", [s5.xml(), pv.xml()], [("a", s5.out_ref("OLE DB Source Output"), pv.in_ref("Pivot Default Input"))])
    adocm = conmgr("DW ADO.NET", "ADO.NET:System.Data.SqlClient.SqlConnection, System.Data, Version=4.0.0.0, Culture=neutral, PublicKeyToken=b77a5c561934e089",
                   "Data Source=.;Initial Catalog=AdventureWorksLTDW2016;Integrated Security=True;")
    xlcm = conmgr("Report Workbook", "EXCEL", 'Provider=Microsoft.ACE.OLEDB.12.0;Data Source=C:\\SSIS2016Cookbook\\Files\\CategorySummary.xlsx;Extended Properties="Excel 12.0 XML;HDR=YES";')
    files["ExportSales.dtsx"] = package("ExportSales", [exp1, exp2], [Con(exp1.ref, exp2.ref)], cms=[adocm, xlcm])

    # ---- Legacy2012 (PackageFormatVersion 6): GUID class ids, assembly-qualified task names
    d6 = "Package\\Copy Order Provenance"
    g_src, g_der, g_dst = "{165A526D-D5DE-47FF-96A6-F8274C19826B}", "{49928E82-9C4E-49F0-AABE-3812B82707EC}", "{4ADA7EAA-136C-4215-8098-D7A7C27FC0D1}"
    ocols = [("OrderSource", "wstr", 20), ("OrderCount", "i4", 0)]
    s6 = Comp(d6, "Order Sources", g_src, "OLE DB Source", p={"SqlCommand": "SELECT OrderSource, COUNT(*) AS OrderCount FROM SalesOrder GROUP BY OrderSource", "AccessMode": 2},
              conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_Source]", src_id), outputs=[{"name": "OLE DB Source Output", "cols": ocols, "ext": ocols}])
    o = "OLE DB Source Output"
    dv = Comp(d6, "Add Load Id", g_der, "Derived Column", inputs=[{"name": "Derived Column Input"}],
              outputs=[{"name": "Derived Column Output", "sync": "Derived Column Input", "cols": [
                  ("LoadID", "i4", 0, {"Expression": "@[User::LoadID]", "FriendlyExpression": "@[User::LoadID]"}),
                  ("SourceUpper", "wstr", 20, {"Expression": f"UPPER(#{{{s6.col(o, 'OrderSource')}}})", "FriendlyExpression": "UPPER(OrderSource)"})]}])
    d6cols = [("SourceUpper", dv.col("Derived Column Output", "SourceUpper"), "wstr", 20, {}, "OrderSource"), ("OrderCount", s6.col(o, "OrderCount"), "i4", 0, {}, "OrderCount"),
              ("LoadID", dv.col("Derived Column Output", "LoadID"), "i4", 0, {}, "LoadID")]
    t6 = Comp(d6, "DimOrderProvenance", g_dst, "OLE DB Destination", p={"OpenRowset": "[DimOrderProvenance]", "AccessMode": 3},
              conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
              inputs=[{"name": "OLE DB Destination Input", "cols": d6cols, "ext": [("OrderSource", "wstr", 20), ("OrderCount", "i4", 0), ("LoadID", "i4", 0)]}])
    df6 = dataflow(d6, "Copy Order Provenance", [s6.xml(), dv.xml(), t6.xml()],
                   [("a", s6.out_ref(o), dv.in_ref("Derived Column Input")), ("b", dv.out_ref("Derived Column Output"), t6.in_ref("OLE DB Destination Input"))], fmt=6)
    clear = sql_task("Package\\Clear DimOrderProvenance", "Clear DimOrderProvenance", dw_id, "DELETE FROM DimOrderProvenance", fmt=6)
    # ---- NotifyLoad: a parameterized Execute SQL bound to a constant variable, and a literal Send Mail (both split onto registry components)
    smtp2 = smtp.replace("mail.example.com", "smtp.example.com")
    purge2 = sql_task("Package\\Purge Region Stage", "Purge Region Stage", dw_id, "DELETE FROM StageSales WHERE Region = ?",
                      params=[("0", "User::Region", "Input", 130)])
    note = Exe("Package\\Tell Data Ops", "Tell Data Ops", "Microsoft.SendMailTask", "Send Mail Task",
               data=f'        <SendMailTask:SendMailTaskData\n          SendMailTask:SMTPServer={a(gid("cm", "SMTP"))}\n          SendMailTask:From="etl@example.com"\n'
                    '          SendMailTask:To="dataops@example.com;oncall@example.com"\n          SendMailTask:Subject="Region stage purged"\n'
                    '          SendMailTask:Priority="High"\n'
                    '          SendMailTask:MessageSource="The West region staging rows were purged." xmlns:SendMailTask="www.microsoft.com/sqlserver/dts/tasks/sendmailtask" />')
    files["NotifyLoad.dtsx"] = package("NotifyLoad", [purge2, note], [Con(purge2.ref, note.ref)], cms=[smtp2], variables=[("Region", 8, "West")])
    files["Legacy2012.dtsx"] = package("Legacy2012", [clear, df6], [Con(clear.ref, df6.ref)], variables=[("LoadID", 3, 42)], fmt=6)
    return files


# ======================================================================= registry shapes

def fs_task(ref, name, op, src, dst=None, overwrite=True):
    dd = f"\n          TaskDestinationPath={a(gid('cm', dst))}" if dst else ""
    return Exe(ref, name, "Microsoft.FileSystemTask", "File System Task",
               data=f'        <FileSystemData\n          TaskOperationType={a(op)}\n          TaskSourcePath={a(gid("cm", src))}{dd}\n'
                    f'          TaskOverwriteDestFile={a(str(overwrite))} />')


def ftp_task(ref, name, conn, op, local, remote, overwrite=True, ascii=False):
    return Exe(ref, name, "Microsoft.FtpTask", "FTP Task",
               data=f'        <FtpData\n          ConnectionName={a(gid("cm", conn))}\n          TaskOperationType={a(op)}\n          TaskLocalPath={a(local)}\n'
                    f'          TaskRemotePath={a(remote)}\n          TaskOverwriteDest={a(str(overwrite))}\n          TaskTransferAscii={a(str(ascii))} />')


def dest(df_ref, name, table, src_cols, conn_id, p=None):
    """OLE DB destination: src_cols = [(input column, upstream lineage, type, length, destination column)]."""
    return Comp(df_ref, name, "Microsoft.OLEDBDestination", "OLE DB Destination", p={"OpenRowset": f"[{table}]", "AccessMode": 3, **(p or {})},
                conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", conn_id),
                inputs=[{"name": "OLE DB Destination Input", "cols": [(c, lin, t, ln, {}, e) for c, lin, t, ln, e in src_cols],
                         "ext": [(e, t, ln) for c, lin, t, ln, e in src_cols]}])


def registry() -> dict:
    """Small split packages, one per registry component shape the converter maps (file / FTP tasks, result sets, flat file loads, parameterized and
    fast-load copies, a data flow on dataframe_transform_chain, a SQL lookup, an SCD wizard flow). Not from a sample repo: written for the tests."""
    dw_id = gid("cm", "cmgr_DW")
    files = {
        "cmgr_DW.conmgr": project_conmgr("cmgr_DW", "OLEDB", "Data Source=.;Initial Catalog=SalesDW;Provider=SQLNCLI11.1;Integrated Security=SSPI;"),
        "Project.params": '<?xml version="1.0"?>\n<SSIS:Parameters xmlns:SSIS="www.microsoft.com/SqlServer/SSIS" />\n',
    }
    pkgs = [("FileOps.dtsx", True), ("FtpOps.dtsx", True), ("SqlResults.dtsx", True), ("LoadOrders.dtsx", True), ("ShapeOrders.dtsx", True),
            ("DimProductScd.dtsx", True)]
    files["RegistryShapes.dtproj"] = dtproj("RegistryShapes", pkgs, ["cmgr_DW"])

    def folder(name, path, usage=2):
        return conmgr(name, "FILE", path, inner_attrs=f'\n      DTS:FileUsageType="{usage}"')

    # ---- FileOps: literal File System tasks (create, copy, move to a UNC share, empty a folder) and one the components do not cover (DeleteFile)
    cms = [folder("Landing Folder", "C:\\ETL\\Landing", 3), folder("Orders File", "C:\\ETL\\Drop\\orders.csv", 0),
           folder("Archive Share", "\\\\fileserver\\etl\\archive"), folder("Scratch Folder", "C:\\ETL\\Scratch"), folder("Marker File", "C:\\ETL\\Drop\\ready.flag", 0)]
    t = [fs_task("Package\\Make Landing", "Make Landing", "CreateDirectory", "Landing Folder", overwrite=False),
         fs_task("Package\\Copy Orders", "Copy Orders", "CopyFile", "Orders File", "Landing Folder", overwrite=False),
         fs_task("Package\\Archive Orders", "Archive Orders", "MoveFile", "Orders File", "Archive Share"),
         fs_task("Package\\Clear Scratch", "Clear Scratch", "DeleteDirectoryContent", "Scratch Folder"),
         fs_task("Package\\Remove Marker", "Remove Marker", "DeleteFile", "Marker File")]
    files["FileOps.dtsx"] = package("FileOps", t, [Con(t[0].ref, t[1].ref), Con(t[1].ref, t[2].ref, n=1), Con(t[2].ref, t[4].ref, n=2)], cms=cms)

    # ---- FtpOps: literal FTP send and receive
    ftp_cm = conmgr("Partner FTP", "FTP", "ftp.partner.example:21",
                    inner_extra='      <DTS:FtpConnection\n        DTS:ServerName="ftp.partner.example"\n        DTS:ServerPort="21"\n        DTS:ServerUserName="etl"\n'
                                '        DTS:UsePassiveMode="True">\n        <DTS:Property\n          DTS:Name="ServerPassword"\n          Sensitive="1"\n'
                                '          Encrypted="1">AQAAANCMnd8BFdERjHoAwE</DTS:Property>\n      </DTS:FtpConnection>\n')
    t = [ftp_task("Package\\Send Report", "Send Report", "Partner FTP", "Send", "Outbox File", "/inbound"),
         ftp_task("Package\\Fetch Orders", "Fetch Orders", "Partner FTP", "Receive", "Inbox Folder", "/outbound/orders_*.csv", overwrite=False)]
    files["FtpOps.dtsx"] = package("FtpOps", t, [Con(t[0].ref, t[1].ref)],
                                   cms=[ftp_cm, folder("Outbox File", "C:\\ETL\\Out\\report.csv", 0), folder("Inbox Folder", "C:\\ETL\\In")])

    # ---- SqlResults: Execute SQL with a single-row and a full result set (variables no other task reads)
    t = [sql_task("Package\\Count Customers", "Count Customers", dw_id, "SELECT COUNT(*) AS Customers FROM DimCustomer", "ResultSetType_SingleRow",
                  [("0", "User::CustomerCount")]),
         sql_task("Package\\List Regions", "List Regions", dw_id, "SELECT RegionCode, RegionName FROM DimRegion ORDER BY RegionCode", "ResultSetType_Rowset",
                  [("0", "User::Regions")])]
    files["SqlResults.dtsx"] = package("SqlResults", t, [Con(t[0].ref, t[1].ref)], variables=[("CustomerCount", 3, 0), ("Regions", 13, "")])

    # ---- LoadOrders: flat file -> table, then a parameterized fast-load copy
    d1 = "Package\\Load Orders File"
    ffcols = [("OrderNo", 129, 10), ("Customer", 129, 50), ("Amount", 129, 12), ("Region", 129, 4), ("Status", 129, 8)]
    orders_cm = flat_cm("Orders CSV", "C:\\ETL\\Drop\\orders.csv", ffcols)
    ff = Comp(d1, "Orders CSV", "Microsoft.FlatFileSource", "Flat File Source", p={"RetainNulls": True},
              conn=("FlatFileConnection", "Package.ConnectionManagers[Orders CSV]", gid("cm", "Orders CSV")),
              outputs=[{"name": "Flat File Source Output", "cols": [(c, "str", w) for c, _, w in ffcols], "ext": [(c, "str", w) for c, _, w in ffcols]}])
    fo = "Flat File Source Output"
    st = dest(d1, "StageOrders", "StageOrders", [(c, ff.col(fo, c), "str", w, e) for (c, _, w), e in
                                                 zip(ffcols, ["OrderNumber", "Customer", "Amount", "Region", "Status"])], dw_id)
    load = dataflow(d1, "Load Orders File", [ff.xml(), st.xml()], [("a", ff.out_ref(fo), st.in_ref("OLE DB Destination Input"))])
    d2 = "Package\\Copy Paid Orders"
    pcols = [("OrderNumber", "wstr", 10), ("Customer", "wstr", 50), ("Amount", "wstr", 12)]
    src = Comp(d2, "Paid Orders", "Microsoft.OLEDBSource", "OLE DB Source",
               p={"SqlCommand": "SELECT OrderNumber, Customer, Amount FROM StageOrders WHERE Status = ?", "AccessMode": 2,
                  "ParameterMapping": f'"Parameter0:Input",{gid("var", "Status")};'},
               conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id), outputs=[{"name": "OLE DB Source Output", "cols": pcols, "ext": pcols}])
    so = "OLE DB Source Output"
    pd2 = dest(d2, "PaidOrders", "PaidOrders", [(c, src.col(so, c), t_, ln, c) for c, t_, ln in pcols], dw_id,
               p={"FastLoadOptions": "TABLOCK,CHECK_CONSTRAINTS", "FastLoadKeepIdentity": True, "FastLoadKeepNulls": False, "FastLoadMaxInsertCommitSize": 500})
    copy = dataflow(d2, "Copy Paid Orders", [src.xml(), pd2.xml()], [("a", src.out_ref(so), pd2.in_ref("OLE DB Destination Input"))])
    files["LoadOrders.dtsx"] = package("LoadOrders", [load, copy], [Con(load.ref, copy.ref)], cms=[orders_cm], variables=[("Status", 8, "PAID")])

    # ---- ShapeOrders: derived column -> lookup -> conditional split -> sort / row count (dataframe_transform_chain), aggregate -> multicast -> table and
    #      Excel sheet, and a plain SQL lookup with a no-match output (lookup)
    d3 = "Package\\Shape Orders"
    ocols = [("OrderNumber", "wstr", 10), ("Customer", "wstr", 50), ("Amount", "i4", 0), ("Region", "wstr", 4)]
    s3 = Comp(d3, "Orders", "Microsoft.OLEDBSource", "OLE DB Source", p={"SqlCommand": "SELECT OrderNumber, Customer, Amount, Region FROM Orders", "AccessMode": 2},
              conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id), outputs=[{"name": so, "cols": ocols, "ext": ocols}])
    dv = Comp(d3, "Normalize", "Microsoft.DerivedColumn", "Derived Column", inputs=[{"name": "Derived Column Input"}],
              outputs=[{"name": "Derived Column Output", "sync": "Derived Column Input", "cols": [
                  ("CustomerUpper", "wstr", 50, {"Expression": f"UPPER(TRIM(#{{{s3.col(so, 'Customer')}}}))", "FriendlyExpression": "UPPER(TRIM(Customer))"}),
                  ("AmountBand", "wstr", 5, {"Expression": f'#{{{s3.col(so, "Amount")}}} >= 100 ? "big" : "small"', "FriendlyExpression": 'Amount >= 100 ? "big" : "small"'})]}])
    do = "Derived Column Output"
    lk = Comp(d3, "Region Names", "Microsoft.Lookup", "Lookup",
              p={"SqlCommand": "SELECT RegionCode, RegionName FROM DimRegion", "ConnectionType": 0, "CacheType": 0, "NoMatchBehavior": 1},
              conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
              inputs=[{"name": "Lookup Input", "cols": [("Region", s3.col(so, "Region"), "wstr", 4, {"JoinToReferenceColumn": "RegionCode"})]}],
              outputs=[{"name": "Lookup Match Output", "sync": "Lookup Input", "excl": 1, "cols": [("RegionName", "wstr", 30, {"CopyFromReferenceColumn": "RegionName"})]},
                       {"name": "Lookup No Match Output", "sync": "Lookup Input", "excl": 1},
                       {"name": "Lookup Error Output", "error": True, "sync": "Lookup Input", "excl": 1}])
    sp = Comp(d3, "By Band", "Microsoft.ConditionalSplit", "Conditional Split",
              inputs=[{"name": "Conditional Split Input", "cols": [("AmountBand", dv.col(do, "AmountBand"), "wstr", 5)]}],
              outputs=[{"name": "Big", "sync": "Conditional Split Input", "excl": 1,
                        "props": {"Expression": f'#{{{dv.col(do, "AmountBand")}}} == "big"', "FriendlyExpression": 'AmountBand == "big"', "EvaluationOrder": 0}},
                       {"name": "Small", "sync": "Conditional Split Input", "excl": 1, "props": {"IsDefaultOut": "true"}}])
    srt = Comp(d3, "Sort Big", "Microsoft.Sort", "Sort", p={"EliminateDuplicates": False},
               inputs=[{"name": "Sort Input", "cols": [("Amount", s3.col(so, "Amount"), "i4", 0, {"NewSortKeyPosition": -1})]}],
               outputs=[{"name": "Sort Output"}])
    rc = Comp(d3, "Count Small", "Microsoft.RowCount", "Row Count", p={"VariableName": "User::SmallCount"},
              inputs=[{"name": "Row Count Input 1"}], outputs=[{"name": "Row Count Output 1", "sync": "Row Count Input 1"}])
    shaped = [("OrderNumber", s3.col(so, "OrderNumber"), "wstr", 10, "OrderNumber"), ("CustomerUpper", dv.col(do, "CustomerUpper"), "wstr", 50, "Customer"),
              ("Amount", s3.col(so, "Amount"), "i4", 0, "Amount"), ("RegionName", lk.col("Lookup Match Output", "RegionName"), "wstr", 30, "RegionName")]
    big = dest(d3, "BigOrders", "BigOrders", shaped, dw_id)
    small = dest(d3, "SmallOrders", "SmallOrders", shaped, dw_id)
    orphan = dest(d3, "UnknownRegion", "UnknownRegionOrders", [("OrderNumber", s3.col(so, "OrderNumber"), "wstr", 10, "OrderNumber"),
                                                               ("Region", s3.col(so, "Region"), "wstr", 4, "Region")], dw_id)
    comps = [s3, dv, lk, sp, srt, rc, big, small, orphan]
    paths = [("a", s3.out_ref(so), dv.in_ref("Derived Column Input")), ("b", dv.out_ref(do), lk.in_ref("Lookup Input")),
             ("c", lk.out_ref("Lookup Match Output"), sp.in_ref("Conditional Split Input")), ("d", sp.out_ref("Big"), srt.in_ref("Sort Input")),
             ("e", srt.out_ref("Sort Output"), big.in_ref("OLE DB Destination Input")), ("f", sp.out_ref("Small"), rc.in_ref("Row Count Input 1")),
             ("g", rc.out_ref("Row Count Output 1"), small.in_ref("OLE DB Destination Input")),
             ("h", lk.out_ref("Lookup No Match Output"), orphan.in_ref("OLE DB Destination Input"))]
    shape = dataflow(d3, "Shape Orders", [c.xml() for c in comps], paths)
    d4 = "Package\\Summarize Regions"
    s4 = Comp(d4, "Orders", "Microsoft.OLEDBSource", "OLE DB Source", p={"OpenRowset": "[Orders]", "AccessMode": 0},
              conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id), outputs=[{"name": so, "cols": ocols, "ext": ocols}])
    ag = Comp(d4, "Per Region", "Microsoft.Aggregate", "Aggregate",
              inputs=[{"name": "Aggregate Input 1", "cols": [("Region", s4.col(so, "Region"), "wstr", 4), ("Amount", s4.col(so, "Amount"), "i4", 0)]}],
              outputs=[{"name": "Aggregate Output 1", "cols": [
                  ("Region", "wstr", 4, {"AggregationType": 0, "AggregationColumnId": "#{" + f"{d4}\\Per Region.Inputs[Aggregate Input 1].Columns[Region]" + "}"}),
                  ("Orders", "i8", 0, {"AggregationType": 2}),
                  ("Total", "i8", 0, {"AggregationType": 4, "AggregationColumnId": "#{" + f"{d4}\\Per Region.Inputs[Aggregate Input 1].Columns[Amount]" + "}"})]}])
    ao = "Aggregate Output 1"
    mc = Comp(d4, "Fan Out", "Microsoft.Multicast", "Multicast", inputs=[{"name": "Multicast Input 1"}],
              outputs=[{"name": "Multicast Output 1", "sync": "Multicast Input 1"}, {"name": "Multicast Output 2", "sync": "Multicast Input 1"}])
    rsum = dest(d4, "RegionSummary", "RegionSummary", [(c, ag.col(ao, c), t_, ln, c) for c, t_, ln in [("Region", "wstr", 4), ("Orders", "i8", 0), ("Total", "i8", 0)]], dw_id)
    xl = Comp(d4, "Region Sheet", "Microsoft.ExcelDestination", "Excel Destination", p={"OpenRowset": "Regions$", "AccessMode": 0},
              conn=("OleDbConnection", "Package.ConnectionManagers[Region Workbook]", gid("cm", "Region Workbook")),
              inputs=[{"name": "Excel Destination Input", "cols": [(c, ag.col(ao, c), t_, ln, {}, e) for c, t_, ln, e in
                                                                   [("Region", "wstr", 4, "Region"), ("Total", "i8", 0, "Total Amount")]],
                       "ext": [("Region", "wstr", 4), ("Total Amount", "r8", 0)]}])
    summ = dataflow(d4, "Summarize Regions", [s4.xml(), ag.xml(), mc.xml(), rsum.xml(), xl.xml()],
                    [("a", s4.out_ref(so), ag.in_ref("Aggregate Input 1")), ("b", ag.out_ref(ao), mc.in_ref("Multicast Input 1")),
                     ("c", mc.out_ref("Multicast Output 1"), rsum.in_ref("OLE DB Destination Input")), ("d", mc.out_ref("Multicast Output 2"), xl.in_ref("Excel Destination Input"))])
    d5 = "Package\\Match Customers"
    mcols = [("OrderNumber", "wstr", 10), ("Customer", "wstr", 50)]
    s5 = Comp(d5, "Orders", "Microsoft.OLEDBSource", "OLE DB Source", p={"SqlCommand": "SELECT OrderNumber, Customer FROM Orders", "AccessMode": 2},
              conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id), outputs=[{"name": so, "cols": mcols, "ext": mcols}])
    lk5 = Comp(d5, "Find Customer", "Microsoft.Lookup", "Lookup",
               p={"SqlCommand": "SELECT CustomerName, CustomerKey FROM DimCustomer", "ConnectionType": 0, "CacheType": 0, "NoMatchBehavior": 1},
               conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
               inputs=[{"name": "Lookup Input", "cols": [("Customer", s5.col(so, "Customer"), "wstr", 50, {"JoinToReferenceColumn": "CustomerName"})]}],
               outputs=[{"name": "Lookup Match Output", "sync": "Lookup Input", "excl": 1, "cols": [("CustomerKey", "i4", 0, {"CopyFromReferenceColumn": "CustomerKey"})]},
                        {"name": "Lookup No Match Output", "sync": "Lookup Input", "excl": 1},
                        {"name": "Lookup Error Output", "error": True, "sync": "Lookup Input", "excl": 1}])
    oc = dest(d5, "OrderCustomer", "OrderCustomer", [("OrderNumber", s5.col(so, "OrderNumber"), "wstr", 10, "OrderNumber"), ("Customer", s5.col(so, "Customer"), "wstr", 50, "Customer"),
                                                     ("CustomerKey", lk5.col("Lookup Match Output", "CustomerKey"), "i4", 0, "CustomerKey")], dw_id)
    oo = dest(d5, "OrphanOrders", "OrphanOrders", [("OrderNumber", s5.col(so, "OrderNumber"), "wstr", 10, "OrderNumber"), ("Customer", s5.col(so, "Customer"), "wstr", 50, "Customer")], dw_id)
    match = dataflow(d5, "Match Customers", [s5.xml(), lk5.xml(), oc.xml(), oo.xml()],
                     [("a", s5.out_ref(so), lk5.in_ref("Lookup Input")), ("b", lk5.out_ref("Lookup Match Output"), oc.in_ref("OLE DB Destination Input")),
                      ("c", lk5.out_ref("Lookup No Match Output"), oo.in_ref("OLE DB Destination Input"))])
    xlcm = conmgr("Region Workbook", "EXCEL", 'Provider=Microsoft.ACE.OLEDB.12.0;Data Source=C:\\ETL\\Reports\\Regions.xlsx;Extended Properties="Excel 12.0 XML;HDR=YES";')
    files["ShapeOrders.dtsx"] = package("ShapeOrders", [shape, summ, match], [Con(shape.ref, summ.ref), Con(summ.ref, match.ref, n=1)], cms=[xlcm],
                                        variables=[("SmallCount", 3, 0)])

    # ---- DimProductScd: the SCD wizard's flow with start / end dates (new and historical rows get StartDate from a derived column)
    d6 = "Package\\Load DimProduct"
    pc = [("ProductCode", "wstr", 10), ("ProductName", "wstr", 50), ("Color", "wstr", 15), ("Category", "wstr", 20)]
    s6 = Comp(d6, "StgProduct", "Microsoft.OLEDBSource", "OLE DB Source", p={"OpenRowset": "[StgProduct]", "AccessMode": 0},
              conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id), outputs=[{"name": so, "cols": pc, "ext": pc}])
    scd = Comp(d6, "Slowly Changing Dimension", "Microsoft.SCD", "Slowly Changing Dimension",
               p={"SqlCommand": "SELECT [ProductCode], [ProductName], [Color], [Category], [StartDate], [EndDate] FROM [DimProduct]",
                  "CurrentRowWhere": "[EndDate] IS NULL", "UpdateChangingAttributeHistory": False, "FailOnFixedAttributeChange": True, "EnableInferredMember": False},
               conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
               inputs=[{"name": "Slowly Changing Dimension Input", "cols": [(c, s6.col(so, c), t_, ln, {"ColumnType": k}, c) for (c, t_, ln), k in zip(pc, (1, 2, 3, 4))],
                        "ext": pc}],
               outputs=[{"name": n, "sync": "Slowly Changing Dimension Input"} for n in ("Unchanged Output", "New Output", "Fixed Attribute Output",
                                                                                        "Changing Attribute Updates Output", "Historical Attribute Inserts Output",
                                                                                        "Inferred Member Updates Output")])
    start_new = Comp(d6, "Start New", "Microsoft.DerivedColumn", "Derived Column", inputs=[{"name": "Derived Column Input"}],
                     outputs=[{"name": "Derived Column Output", "sync": "Derived Column Input", "cols": [
                         ("StartDate", "dbTimeStamp", 0, {"Expression": "@[System::StartTime]", "FriendlyExpression": "@[System::StartTime]"})]}])
    upd = Comp(d6, "Update Changing", "Microsoft.OLEDBCommand", "OLE DB Command",
               p={"SqlCommand": "UPDATE [DimProduct] SET [ProductName] = ? WHERE [ProductCode] = ? AND [EndDate] IS NULL"},
               conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
               inputs=[{"name": "OLE DB Command Input", "cols": [("ProductName", s6.col(so, "ProductName"), "wstr", 50, {}, "Param_0"),
                                                                 ("ProductCode", s6.col(so, "ProductCode"), "wstr", 10, {}, "Param_1")],
                        "ext": [("Param_0", "wstr", 50), ("Param_1", "wstr", 10)]}],
               outputs=[{"name": "OLE DB Command Output", "sync": "OLE DB Command Input"}])
    expire = Comp(d6, "Expire Version", "Microsoft.OLEDBCommand", "OLE DB Command",
                  p={"SqlCommand": "UPDATE [DimProduct] SET [EndDate] = CURRENT_TIMESTAMP WHERE [ProductCode] = ? AND [EndDate] IS NULL"},
                  conn=("OleDbConnection", "Project.ConnectionManagers[cmgr_DW]", dw_id),
                  inputs=[{"name": "OLE DB Command Input", "cols": [("ProductCode", s6.col(so, "ProductCode"), "wstr", 10, {}, "Param_0")], "ext": [("Param_0", "wstr", 10)]}],
                  outputs=[{"name": "OLE DB Command Output", "sync": "OLE DB Command Input"}])
    start_ver = Comp(d6, "Start Version", "Microsoft.DerivedColumn", "Derived Column", inputs=[{"name": "Derived Column Input"}],
                     outputs=[{"name": "Derived Column Output", "sync": "Derived Column Input", "cols": [
                         ("StartDate", "dbTimeStamp", 0, {"Expression": "@[System::StartTime]", "FriendlyExpression": "@[System::StartTime]"})]}])
    ins_cols = [(c, s6.col(so, c), t_, ln, c) for c, t_, ln in pc]
    ins_new = dest(d6, "Insert New", "DimProduct", ins_cols + [("StartDate", start_new.col("Derived Column Output", "StartDate"), "dbTimeStamp", 0, "StartDate")], dw_id)
    ins_ver = dest(d6, "Insert Version", "DimProduct", ins_cols + [("StartDate", start_ver.col("Derived Column Output", "StartDate"), "dbTimeStamp", 0, "StartDate")], dw_id)
    comps6 = [s6, scd, start_new, ins_new, upd, expire, start_ver, ins_ver]
    paths6 = [("a", s6.out_ref(so), scd.in_ref("Slowly Changing Dimension Input")), ("b", scd.out_ref("New Output"), start_new.in_ref("Derived Column Input")),
              ("c", start_new.out_ref("Derived Column Output"), ins_new.in_ref("OLE DB Destination Input")),
              ("d", scd.out_ref("Changing Attribute Updates Output"), upd.in_ref("OLE DB Command Input")),
              ("e", scd.out_ref("Historical Attribute Inserts Output"), expire.in_ref("OLE DB Command Input")),
              ("f", expire.out_ref("OLE DB Command Output"), start_ver.in_ref("Derived Column Input")),
              ("g", start_ver.out_ref("Derived Column Output"), ins_ver.in_ref("OLE DB Destination Input"))]
    files["DimProductScd.dtsx"] = package("DimProductScd", [dataflow(d6, "Load DimProduct", [c.xml() for c in comps6], paths6)])
    return files


def mj_in(df_ref, side, col):
    return f"{df_ref}\\Join Categories.Inputs[Merge Join {side} Input].Columns[{col}]"


ENV_SQL = """-- Generated by SSMS: Integration Services Catalogs > SSISDB > ETL > Environments > Dev > Properties > Script (shape only; values are samples)
DECLARE @var sql_variant
EXEC [SSISDB].[catalog].[create_environment] @environment_name=N'Dev', @environment_description=N'', @folder_name=N'ETL'
GO
DECLARE @var sql_variant = N'C:\\Data\\Dev\\Inbound'
EXEC [SSISDB].[catalog].[create_environment_variable] @variable_name=N'InboundFolder', @sensitive=False, @description=N'', @environment_name=N'Dev', @folder_name=N'ETL', @value=N'C:\\Data\\Dev\\Inbound', @data_type=N'String'
GO
EXEC [SSISDB].[catalog].[create_environment_variable] @variable_name=N'SmtpPassword', @sensitive=True, @description=N'', @environment_name=N'Dev', @folder_name=N'ETL', @value=N'not-a-real-secret', @data_type=N'String'
GO
EXEC [SSISDB].[catalog].[set_object_parameter_value] @object_type=20, @parameter_name=N'InboundFolder', @object_name=N'SSISCookbook', @folder_name=N'ETL', @project_name=N'SSISCookbook', @value_type=N'R', @parameter_value=N'InboundFolder'
GO
EXEC [SSISDB].[catalog].[set_object_parameter_value] @object_type=20, @parameter_name=N'SmtpPassword', @object_name=N'SSISCookbook', @folder_name=N'ETL', @project_name=N'SSISCookbook', @value_type=N'R', @parameter_value=N'SmtpPassword'
GO
"""


def write(folder: str, files: dict) -> None:
    d = ROOT / folder
    d.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (d / name).write_text(text, encoding="utf-8")


def main():
    write("wwi_daily_etl", wwi())
    cb = cookbook()
    write("cookbook", cb)
    write("registry", registry())
    # the same WWI project as a deployment file (.ispac): a zip of the packages, connection managers, parameters and manifest
    w = wwi()
    with zipfile.ZipFile(ROOT / "Daily ETL.ispac", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="utf-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="dtsx" ContentType="text/xml" /><Default Extension="conmgr" ContentType="text/xml" /><Default Extension="params" ContentType="text/xml" />'
                   '<Default Extension="manifest" ContentType="text/xml" /></Types>')
        z.writestr("@Project.manifest", manifest("Daily ETL", [("DailyETLMain.dtsx", True)], ["WWI_Source_DB", "WWI_DW_Destination_DB"]))
        for n in ("DailyETLMain.dtsx", "WWI_Source_DB.conmgr", "WWI_DW_Destination_DB.conmgr", "Project.params"):
            z.writestr(n, w[n])
    print("wrote", ROOT)


if __name__ == "__main__":
    main()
