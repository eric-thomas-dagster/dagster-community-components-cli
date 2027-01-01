# Reading an Alteryx workflow file

Alteryx workflows are XML. Read them as text (or with `xml.etree.ElementTree` in a throwaway script); never open them in a tool that runs them. This page says where each fact the spec needs is saved.

## Contents

- [File types](#file-types)
- [Document layout](#document-layout)
- [Tools and plugins](#tools-and-plugins)
- [Connections and anchors](#connections-and-anchors)
- [Configuration by tool](#configuration-by-tool)
- [Inputs, outputs and connections to databases](#inputs-outputs-and-connections-to-databases)
- [Macros, apps and constants](#macros-apps-and-constants)

## File types

| Extension | What it is |
|---|---|
| `.yxmd` | workflow |
| `.yxmc` | macro (standard, batch or iterative), called from a workflow |
| `.yxwz` | analytic app (a workflow with interface questions) |
| `.yxzp`, `.yxmz` | zip package of a workflow (or macro) with its macros and data: unzip it into its own empty folder and read what is inside |

All three XML types share the same root: `<AlteryxDocument yxmdVer="...">` with `<Nodes>`, `<Connections>` and `<Properties>`.

## Document layout

```xml
<AlteryxDocument yxmdVer="2023.1">
  <Nodes>
    <Node ToolID="2">
      <GuiSettings Plugin="AlteryxBasePluginsGui.Filter.Filter"><Position x="200" y="54"/></GuiSettings>
      <Properties>
        <Configuration> ... tool settings ... </Configuration>
        <Annotation DisplayMode="0"><Name/><DefaultAnnotationText>[qty] &gt; 2</DefaultAnnotationText></Annotation>
        <MetaInfo connection="True"><RecordInfo><Field name="qty" type="Int32" size="4"/></RecordInfo></MetaInfo>
      </Properties>
      <EngineSettings EngineDll="AlteryxBasePluginsEngine.dll" EngineDllEntryPoint="AlteryxFilter"/>
    </Node>
  </Nodes>
  <Connections>
    <Connection><Origin ToolID="1" Connection="Output"/><Destination ToolID="2" Connection="Input"/></Connection>
  </Connections>
  <Properties> <Constants>...</Constants> <MetaInfo><Name>...</Name></MetaInfo> ... </Properties>
</AlteryxDocument>
```

- **Tool id**: `Node@ToolID`. Use it in the header (`12 (Formula): folded into ...`).
- **Tool type**: `GuiSettings@Plugin`; the short name is the middle part (`AlteryxBasePluginsGui.Filter.Filter` is `Filter`). A macro call has `EngineSettings@Macro="path/to/macro.yxmc"` instead of a plugin.
- **Settings**: `Properties/Configuration`.
- **Label**: the user's `Annotation/AnnotationText` if set, else `DefaultAnnotationText`. Use it to name assets.
- **Saved schema**: `Properties/MetaInfo` per output anchor (`connection="True"`, `"Join"`, ...; no attribute means the single output) lists every field with `name`, `type`, `size`, `scale` as Alteryx last saw them after a run. It is the best evidence of a tool's output columns and types: copy it into the spec.
- **Containers**: `ToolContainer` nodes hold their tools under `<ChildNodes>`. A container whose `Configuration/Disabled value="True"` disables every tool inside it: those tools do not run in Alteryx; drop them and what only they feed.
- **Engine**: `Properties` holding `RunE2` / `RunWithE2` means AMP; `SortedGrouping` means Engine Compatibility Mode (see semantics.md).

## Tools and plugins

Not data tools (drop them, one header line each with the reason): `ToolContainer` (its tools are migrated), `TextBox`, `Comment`, `HtmlBox`, `Explorer`, `Browse` and `BrowseV2` (Dagster shows row counts and previews in materialization metadata), interface tools of apps and macros (`Tab`, `QuestionTextBox`, `TextBox_Question`, `CheckBox`, `CheckBoxGroup`, `DropDown`, `ListBox`, `NumericUpDown`, `Label`, `LabelGroup`, `Link`, `RadioButton`, `RadioButtonGroup`, `FileBrowse`, `FolderBrowse`, `Date`, `Condition`, `Error`, `Map`, `Tree`, `Action`), `MacroInput` / `MacroOutput` (the macro's boundary), `ControlParam` (a batch macro's control parameter), `BlockUntilDone` and `CacheDataset` (pass-through: Dagster already runs a step only after its upstreams and stores each asset's output).

A **Browse** is still evidence: a Text Input read only by a Browse is usually the expected answer typed into the workflow (Weekly Challenge style). Record it in the spec as a *saved answer*: the rewrite's result must equal it.

In-Database tools have plugins `LockInGui.LockIn*` (`LockInInput` is Connect In-DB, `LockInOutput` is Write Data In-DB, and `LockInFilter`, `LockInFormula`, `LockInSelect`, `LockInSummarize`, `LockInJoin`, `LockInUnion`, `LockInSample`, `LockInStreamOut`, `LockInStreamIn`, `LockInBrowse`); older material names them `AlteryxConnectorsGui.InDb*`.

Other short names you will meet: reporting `PortfolioComposerTable`, `PortfolioComposerText`, `PortfolioComposerLayout`, `PortfolioComposerRender`, `PortfolioComposerImage`, `ReportHeader`, `PlotlyCharting` (Interactive Chart), `AlteryxReportChartGui` (Report Chart), `ReportMap`, `Email`; profiling `BasicDataProfile`, `FieldInfo`; spatial `CreatePoints`, `SpatialInfo`, `SpatialMatch`, `FindNearest`, `SpatialProcess`, `TradeArea`; files `Directory`, `BlobInput`, `AlteryxPlugin_SdPrint`; developer `JupyterCode` (Python), `R`, `RunCommand`, `Download`, `JSONParse`, `MongoInput`. Stock macros appear as macro calls: `CountRecords.yxmc`, `SelectRecords.yxmc`, `Cleanse.yxmc` (Data Cleansing), CReW `EnsureFields`, `Runner`, `ConditionalRunner`, `ListRunner`. A plugin with no row in mapping.md is a finding.

## Connections and anchors

`Connection/Origin@ToolID` + `@Connection` (the output anchor) to `Destination@ToolID` + `@Connection` (the input anchor). `Connection@Wireless="True"` is an ordinary link drawn hidden. `Connection@name="#2"` orders the inputs of multi-input tools (Union, Join Multiple, Append Fields).

| Tool | Output anchors | Input anchors |
|---|---|---|
| Filter, Filter In-DB | `True`, `False` | `Input` |
| Join | `Join`, `Left`, `Right` | `Left`, `Right` |
| Join Multiple, Union | `Output` | `Input` (several, ordered by `name`) |
| Unique | `Unique`, `Duplicates` | `Input` |
| Append Fields | `Output` | `Targets`, `Source` |
| Find Replace | `Output` | `Targets` (F), `Source` (R) |
| Dynamic Rename | `Output` | `Targets` (L), `Source` (R) |
| Cleanse macro | `Output26` | `Input2` |
| Any other macro | the `Name` of each Macro Output tool inside it | the `Name` of each Macro Input tool inside it |
| Detour | `Left`, `Right` | `Input` |
| Python / R tool | `Output1`..`Output5` | `Input` (named `#1`, `#2`, ...) |

Only anchors that something reads need an output in Dagster: a Filter whose False anchor is unconnected has one result.

## Configuration by tool

Element paths are relative to `Properties/Configuration`.

| Tool (short plugin name) | Where its settings are |
|---|---|
| `TextInput` | `Fields/Field@name,type,size`, rows in `Data/r/c` (an empty `<c />` is Null) |
| `DbFileInput` (Input Data) | `File` (text; `@FileFormat`, `@RecordLimit`, `@SearchSubDirs`, `@OutputFileName`: `No`, `FileName` (the name only) or `FullPath` / `Yes` (the whole path), added as a field named `FileName`; *values not confirmed: compare with the saved field list*), `FormatSpecificOptions` (`Delimeter` [sic], `HeaderRow`, `FieldLen`, `CodePage`, ...); saved schema in MetaInfo |
| `DbFileOutput` (Output Data) | `File`, `FormatSpecificOptions/OutputOption` (database: Create, Append, Overwrite, Update, ...), `MultiFile`, `MultiFileField`, `MultiFileType`, `KeepField`, `Disable` (True: the tool writes nothing) |
| `AlteryxSelect` / `Select` | `SelectFields/SelectField@field,selected,rename,type,size` (`*Unknown` is the row for new fields), `OrderChanged`. With `OrderChanged` `False` the list can hold only the fields somebody changed, and the columns keep the order they came in: a renamed field stays in its place (*inferred from saved files*) |
| `Filter` | `Mode` (`Simple` or `Custom`); Custom: `Expression`; Simple: `Simple/Field`, `Simple/Operator`, `Simple/Operands/Operand` |
| `Formula` | `FormulaFields/FormulaField@field,type,size,scale,expression,enabled` |
| `MultiRowFormula` | `UpdateField@value`, `UpdateField_Name`, `CreateField_Name`, `CreateField_Type`, `CreateField_Size`, `OtherRows`, `Expression`, `GroupByFields/Field` |
| `MultiFieldFormula` | `Fields/Field`, `FieldType`, `Expression`, `CopyOutput`, `OutputPrefix`, `OutputSuffix`, `ChangeFieldType`, `OutputFieldType` |
| `Sample` | `Mode` (`First`, `Last`, `Skip`, `NthRecord`, `1inN`, `Random`, ...), `N`, `GroupFields/Field` |
| `Sort` | `SortInfo@locale` (`"0"` = code-point order, else dictionary order), `SortInfo/Field@field,order` |
| `Unique` | `UniqueFields/Field@field` |
| `RecordID` | `FieldName`, `StartValue`, `FieldType`, `FieldSize`, `Position`, `GroupFields/Field` |
| `Join` | `JoinInfo[@connection='Left']/Field@field`, `JoinInfo[@connection='Right']/Field@field` (pairs in order), `Configuration@joinByRecordPos` ("True" joins by record position), `SelectConfiguration/Configuration/SelectFields` (the grid, names `Left_<f>` / `Right_<f>`) |
| `JoinMultiple` | `JoinByRecPos`, `JoinFields/JoinInfo`, `OutputJoinOnly`, `CartesianMode`, `SelectConfiguration` |
| `Union` | `Mode` (`ByName`, `ByPos`, `ManualDelayed`; the manual mapping is `MultiMetaInfo/MetaInfo@name` = the connection, `RecordInfo/Field@name,column`: fields with the same `column` number go together, and the first input names them), `ByName_OutputMode`, `SetOutputOrder`, `OutputOrder/Connection` |
| `AppendFields` | `CartesianMode`, `SelectConfiguration` |
| `Summarize` | `SummarizeFields/SummarizeField@field,action,rename` (`action` is `GroupBy`, `Sum`, `Count`, `CountNonNull`, `CountNull`, `CountDistinct`, `Min`, `Max`, `Avg`, `AvgNo0`, `First`, `Last`, `Median`, `Concat` with `Concat_Start`, `Separator`, `Concat_End`, ...) |
| `CrossTab` | `GroupFields/Field`, `HeaderField@field`, `DataField@field`, `Methods/Method@method`, `Methods/Separator` |
| `Transpose` | `KeyFields/Field`, `DataFields/Field@field,selected` |
| `RunningTotal` | `RunningTotalFields/Field`, `GroupByFields/Field` |
| `Tile` | `Method`, `EqualRecords/NumTiles`, `EqualRecords/SortField`, `Manual/Field`, `Manual/Cutoffs`, `UniqueValue/Field`, `GroupFields/Field` |
| `GenerateRows` | `UpdateField`, `UpdateField_Name`, `CreateField_Name`, `CreateField_Type`, `CreateField_Size`, `Expression_Init`, `Expression_Cond`, `Expression_Loop` |
| `FindReplace` | `FieldFind` (the searched field), `FieldSearch` (the lookup's find value), `ReplaceFoundField` (the lookup's new text), `FindMode` (`FindAny`, `FindWhole`, `FindBegin`), `NoCase`, `MatchWholeWord`, `ReplaceMode` (`Replace`, `Append`), `ReplaceMultipleFound`, `ReplaceAppendFields/Field` |
| `DynamicReplace` | `Field_FieldName` (the lookup column that names the field to change), `Field_Expression` (the column with the condition), `Field_OutputValue` (the column with the new value), `ValueIsExpression`, `FieldTypeMode`, `Unmatched_Behavior`; anchors `Input` (data) and `Expressions` (lookup) |
| `TextToColumns` | `Field`, `Delimeters@value` [sic], `NumFields`, `ErrorHandling`, `RootName`, `Flags` (split to rows saves neither ErrorHandling nor RootName: no `RootName` element means split to rows, whatever `NumFields` says; an empty `RootName` element means columns named `1`, `2`, `3`) |
| `RegEx` | `Field`, `RegExExpression@value`, `CaseInsensitve` [sic], `Method` (`ParseComplex` is Parse, `ParseSimple` is Tokenize, `Replace`, `Match`), `ParseSimple/SplitToRows`, `ParseComplex/Field`, `Match/ErrorUnmatched` |
| `DateTime` | `IsFrom`, `InputFieldName`, `Format`, `OutputFieldName`, `Language` |
| `DynamicRename` | `RenameMode` (`FirstRow`, `Formula`, `Add`, `Remove`, `RightInputRows`), `Fields/Field`, `NamesFromRows/OldName`, `NamesFromRows/NewName`, `NamesFromRows/InputMode`, `Expression`, `AddPrefixSuffix/Type`, `AddPrefixSuffix/Text`, `RemovePrefixSuffix/...` |
| `DynamicInput` | `Mode`, `InputConfiguration/Configuration/File`, `ReadList_Field`, `ReadList_Type` |
| `Download` | `URLField`, `Payload/HTTPAction`, `Headers/NameValues/NameValue`, `Payload/...`, `OutputMode`, `UserName`, `Password` (never copy) |
| `JupyterCode` (Python tool) | the notebook JSON (cells) inside the configuration |
| `R` | `RScript` |
| `RunCommand` | `ProgramName`, `Arguments` (never copy: may hold credentials), `InputConfiguration`, `OutputConfiguration` |
| `Detour` | `DetourRight` (which branch runs) |

The XML keeps Alteryx's own spellings (`Delimeter`, `CaseInsensitve`). When a setting you need is not where this table says, find it in the XML and record its path in the spec; do not guess a default.

## Inputs, outputs and connections to databases

The `File` text decides the kind of source or target:

| `File` text | Kind |
|---|---|
| `C:\data\orders.csv`, `\\server\share\x.xlsx\|\|\|Sheet1$`, relative paths | a file; the part after `\|\|\|` is the sheet or table (`` `Sheet1$` ``) |
| `*.csv` wildcards | every matching file, unioned |
| `odbc:DSN=...;UID=...;PWD=...\|\|\|SELECT ...` | ODBC (also `oledb:`, `ocidb:`, `snowbl:`, `sfdb:`, `postgres:`, `mysql:`, `teradata:`, `redshift:`); after `\|\|\|`, the table or query |
| `aka:MyAlias\|\|\|table` | a saved connection alias (credentials live in the user's or server's alias store, not in the file) |
| `...yxdb` | Alteryx's own binary format |

Never copy a connection string, user or password (`PWD=`, `Password=`, `__EncPwd__`) into the spec, the code or the chat. Name each connection by its non-secret parts (DSN, driver, server, database, alias): `ALTERYX_CONN_<DSN>` for example, and record only that name.

A Windows path in a workflow (`C:\Users\me\data\orders.csv`) is not reachable from Dagster: map every file to a path under one data directory read from an environment variable (`ALTERYX_DATA_DIR`), and list each mapping in the spec.

## Macros, apps and constants

- **Macro call**: a node with `EngineSettings@Macro`. Find the `.yxmc` next to the workflow, in the package, or in the folder the user names. In the macro file, `Properties/RuntimeProperties/BatchMacro` makes it a **batch** macro (control parameters under `BatchMacro/ControlParams/ControlParam/Name`, `OutputMode`), `Properties/RuntimeProperties/IterativeMacro` an **iterative** one (`Input`, `Output`, `IterationLimit@value`, `LimitBehavior`, `OutputMode`); otherwise it is **standard** (its tools run inline, as if pasted in). The call's `Value@name="BatchMacroGroupBy"` holds a batch macro's group-by pairs. A macro that cannot be found is a finding, not a guess.
- **Macro questions and actions**: the call's `Configuration/Value@name` elements are the answers the workflow gave; the macro's `Question` entries (`Type`, `ToolId@value`, `Name`) and `Action` elements (`Type`, `ToolId`, `Destination` as `<tool id>/<element path>[/@attribute]`, `Replace`, `ReplaceText`) say which setting of which tool each answer replaces. Apply them to the macro's tools in the spec ([tool-recipes.md](tool-recipes.md#macros) has the rules). A macro's `MacroInput` tool may hold saved sample rows: they are test data, not the caller's input.
- **App questions** (`.yxwz`): `Properties/.../Question` entries with `ToolId` and a saved `Default`; an expression may read a question by name. In Dagster an app question becomes run configuration (`dg.Config`) with the saved default.
- **Workflow constants**: `Properties/Constants/Constant` (`Namespace`, `Name`, `Value`, `IsNumeric`): `[User.X]` reads them; `[Engine.WorkflowDirectory]`, `[Engine.TempFilePath]`, `[Engine.IterationNumber]` and similar are engine values (record what each becomes; `ax.engine_constant`).
- **Workflow-level settings** under the root `Properties`: the engine (`RunE2` / `RunWithE2`, `SortedGrouping`), runtime options such as "Disable All Tools that Write Output" and "Cancel Running Workflow on Error", and **Events** (a Run Command or Send Email before run, after run, after run with errors, after run without errors). Element names vary by version: find each in the XML, record its path and value in the spec, and map it with mapping.md (Scheduling and the platform). Never copy an event's command arguments or email credentials.
