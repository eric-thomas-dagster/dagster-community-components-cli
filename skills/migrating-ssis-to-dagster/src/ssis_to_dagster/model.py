"""In-memory model of an SSIS project: packages, control flow, data flows, connection managers, parameters, variables and environments."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ConnMgr:
    id: str                      # DTSID, braces kept
    name: str
    kind: str                    # OLEDB, ADO.NET, FLATFILE, FILE, EXCEL, SMTP, FTP, MULTIFLATFILE, HTTP, ... (CreationName up to the first ':')
    conn_str: str = ""           # secrets removed
    provider: str = ""           # the ADO.NET provider part of CreationName, or OLE DB Provider=
    props: dict = field(default_factory=dict)       # flat file format, columns, FTP server, FILE usage type ...
    expressions: dict = field(default_factory=dict)  # property -> SSIS expression
    scope: str = "package"       # package | project
    secrets: list = field(default_factory=list)     # what was dropped (names only)


@dataclass
class Variable:
    ns: str
    name: str
    dtype: int = 8
    value: object = None
    expression: str | None = None
    read_only: bool = False
    id: str = ""

    @property
    def qname(self) -> str:
        return f"{self.ns}::{self.name}"


@dataclass
class Param:
    name: str
    scope: str                   # Project | Package
    dtype: int = 8
    value: object = None
    sensitive: bool = False
    required: bool = False

    @property
    def qname(self) -> str:
        return f"${self.scope}::{self.name}"


@dataclass
class Constraint:
    frm: str                     # refId of the source executable
    to: str
    value: int = 0               # 0 Success, 1 Failure, 2 Completion
    eval_op: int = 2             # 1 expression, 2 constraint, 3 both, 4 either (missing = 2: what the runtime does, the XSD says 1)
    expression: str = ""
    logical_and: bool = False    # missing = OR across the incoming constraints


@dataclass
class Executable:
    ref: str
    name: str
    kind: str                    # Package Sequence ForLoop ForEach ExecuteSQL DataFlow ExecutePackage Script FileSystem Ftp SendMail Expression ExecuteProcess BulkInsert Other
    creation_name: str = ""
    disabled: bool = False
    props: dict = field(default_factory=dict)
    expressions: dict = field(default_factory=dict)
    children: list = field(default_factory=list)
    constraints: list = field(default_factory=list)
    variables: list = field(default_factory=list)
    handlers: dict = field(default_factory=dict)    # event name -> Executable (kind "Handler")
    max_errors: int = 1
    fail_package_on_failure: bool = False
    fail_parent_on_failure: bool = False
    dataflow: "DataFlow | None" = None
    description: str = ""


@dataclass
class Column:
    lineage: str
    name: str
    dtype: str = ""
    length: int = 0
    precision: int = 0
    scale: int = 0
    codepage: int = 0
    props: dict = field(default_factory=dict)
    ref: str = ""
    upstream: str = ""           # input columns: the lineage they read
    external: str = ""           # input / output columns: externalMetadataColumnId
    sort_key: int = 0


@dataclass
class Port:
    ref: str
    name: str
    columns: list = field(default_factory=list)
    props: dict = field(default_factory=dict)
    is_error: bool = False
    sync_input: str = ""
    external: list = field(default_factory=list)    # externalMetadataColumns (name, dtype, ...)
    exclusion_group: int = 0


@dataclass
class Component:
    ref: str
    name: str
    cls: str                     # normalized: OleDbSource, OleDbDestination, AdoNetSource, ... or the raw class id
    class_id: str = ""
    props: dict = field(default_factory=dict)
    connections: dict = field(default_factory=dict)  # connection name -> connection manager id or name
    inputs: list = field(default_factory=list)
    outputs: list = field(default_factory=list)


@dataclass
class DataFlow:
    components: dict = field(default_factory=dict)   # ref -> Component
    paths: list = field(default_factory=list)        # (start output ref, end input ref)


@dataclass
class Package:
    name: str
    file: str
    format_version: int = 0
    protection: str = ""
    params: list = field(default_factory=list)
    variables: list = field(default_factory=list)
    connections: list = field(default_factory=list)
    root: Executable | None = None
    entry_point: bool = True
    notes: list = field(default_factory=list)


@dataclass
class EnvVariable:
    name: str
    dtype: str = "String"
    value: object = None
    sensitive: bool = False


@dataclass
class Environment:
    name: str
    folder: str = ""
    variables: list = field(default_factory=list)
    references: dict = field(default_factory=dict)  # parameter qname -> environment variable name


@dataclass
class Project:
    name: str = "ssis_project"
    params: list = field(default_factory=list)
    connections: list = field(default_factory=list)
    packages: dict = field(default_factory=dict)     # file name (Foo.dtsx) -> Package
    environments: list = field(default_factory=list)
    model: str = "Project"       # Project | Package deployment model
    source: str = ""             # folder, .ispac or .dtproj
    notes: list = field(default_factory=list)
    secrets: list = field(default_factory=list)

    def conn(self, ref: str, pkg: Package | None = None) -> ConnMgr | None:
        """A connection manager by DTSID, name, `Project.ConnectionManagers[X]` or `Package.ConnectionManagers[X]`, package scope first."""
        if not ref:
            return None
        r = ref.split(":external")[0].strip()
        if "ConnectionManagers[" in r:
            r = r.split("ConnectionManagers[", 1)[1].rstrip("]")
        pools = (pkg.connections if pkg else []) + self.connections
        for c in pools:
            if c.id.lower() == r.lower() or c.name == r:
                return c
        return None
