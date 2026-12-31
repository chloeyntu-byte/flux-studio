# Structure packs

Every winding structure Flux draws is registered by a *structure pack*: a Python package (or file) that defines
`register(flux)` and hands the core its model definition, geometry builder, passive-registry data and structure
rules.  The core (structures, geometry, leg_gaps, flux_form, flux_api, flux_ds, backend, app, ...) holds the workflow,
the parameter screening, the TAP-lead resolution and the shared drawing engines; it asks the registered rules for
everything that depends on one structure.

## Built-in packs

The structures other than the differential inductor are built-in packs in `builtin_packs/`. Every one that is
installed there is always loaded, in the fixed order of
`builtin_packs.ORDER` (the catalog order; `catalog_sha256` depends on it).  The rules and
drawing engines they share are a pack of their own, `winding_rules.passive`: it registers no structure, and the packs that
use it name it in `requires`.  When it is missing, those packs are passed over and `flux_cli.py packs list` says why.

The symmetric differential inductor is always there: its pack is `differential_pack.py` beside the core, and a tree
without `builtin_packs/` has only that structure.

Packs load once per process, on the first read of a model registry or rule table (`structure_rules.packs_ready`), so
a rule asked for first (a preset loaded before the catalog, an import, a migration) gets the same answer as later.
A built-in pack that fails to load is an installation error and raises.

## External packs

`FLUX_PACKS` (`os.pathsep`-separated: a pack file, a pack package directory, or a directory of packs) and the
`packs/` folder of the Flux directory add packs after the built-in ones; `FLUX_PACKS_DISABLE=1` skips them.  An external pack that fails to load is reported
(`structure_packs.report()`) and skipped; whatever it registered before failing is removed again.  Packs run with the
user's permissions -- install only packs you trust.

A pack module sets `FLUX_PACK_API` (1 or 2; default 1), optionally `PACK_NAME` / `PACK_VERSION`, and defines
`register(flux)`:

- API 1: `flux.register_model(definition, builder)` -- a complete model with its own builder
  (`builder(parameters, layers, technology, variant)`).
- API 2 adds `flux.register_structure(definition, builder, registry=None)` -- a structure drawn after the shared
  parameter screening and TAP-lead resolution (`builder(result, layers, technology, model)`), optionally with its
  passive-class registry data; `flux.extend(module, names)` -- attributes added to a core module for callers that
  look a helper up there (an existing name is never overridden); `flux.provide_module(name, module)`; and
  `flux.register_rules(model, rules)` -- the rules of a registered structure (below).

`structure_packs.reset()` (tests) removes the external packs with everything they registered or added; the
built-in packs stay.

## Downloaded packs

The octagonal inductor and the coplanar, stacked and shared-terminal transformers are ready-made packs, released under the MIT license like Flux itself. The [README](../README.md#built-in-structure-and-structure-packs) lists
them with their download links, the download allowance and the checksums; the
Flux page linked there has the same files.  Install the ZIP as it is, with **More > Packs… > Install…** or the command below, and
restart Flux.  Do not copy an unpacked folder into `packs/`: three of these packs belong in `builtin_packs/`, where `install` puts them.

Those three need `winding_rules.passive`, and each of their ZIPs contains it:

- The first one installs it.  Later ZIPs keep the installed copy, also when they carry another version, as long as it is in the range their
  pack asks for.
- When it is outside that range, `install` stops and says which version is needed.  `packs install NEW.zip --trust-code --force` then
  replaces the pack and `winding_rules`, unless another installed pack needs the older version; in that case nothing is changed.
- To update an installed pack, use the same command with `--force`.  In the window, **Install…** replaces only a ZIP that holds a single
  pack; for the others remove the old pack first or use the command line.
- `packs remove` on one pack leaves the others and `winding_rules` alone.  `winding_rules` itself can be removed after the last pack that needs it.

Installing, removing and updating take effect after a restart of Flux.  A saved design names its structure, so it opens only while the pack is installed.

## Installing a pack

Structure packs can be added and removed with one command each:

```sh
python3 -B flux_cli.py packs install my_pack.zip --trust-code   # install a pack archive
python3 -B flux_cli.py packs list [--json]         # every pack: id, version, structures, needed packs, errors
python3 -B flux_cli.py packs verify [ID]           # check installed packs
python3 -B flux_cli.py packs remove ID             # remove a pack
python3 -B flux_cli.py packs pack path/to/pack_dir # build an installable ZIP from a pack folder
python3 -B flux_cli.py packs                       # external packs only, with load errors
```

`install` needs `--trust-code`: a pack is Python that runs inside Flux, so install only packs you trust.  A pack folder may carry a manifest `pack.json`
(`vco.pack.v2`, the format the related tools share):

```json
{"schema": "vco.pack.v2", "id": "my_coil.passive", "kind": "passive", "family": "my_coil", "version": "1.0", "order": 100,
 "name": {"en": "My coil"}, "summary": {"en": "What it draws."}, "license": "MIT",
 "requires": [{"id": "other_pack.passive", "version": ">=1.0,<2"}],
 "provides": {"structures": ["my_coil"]}}
```

The folder has the name before the dot.  The pack id is not a structure id: design files, campaigns and interface files name
structures only.  `packs pack` writes a manifest for a pack that has none; commands accept the id or the name.  One ZIP can
hold several packs (`--with-requires` adds the ones a pack needs); packs for other tools in it are left alone.  ZIPs of the
former format `flux.pack.v1` still install.  `FLUX_PACKS` may also name a folder laid out as `<kind>/<name>/`, shared with
other tools; Flux loads the kind `passive` from it.

A pack is either a single `*.py` file or a package directory containing
`__init__.py`. Flux looks for packs in this order:

1. every entry of the `FLUX_PACKS` environment variable (separated by `:` on
   Linux/macOS, `;` on Windows). An entry may be a pack file, a pack package,
   or a folder of packs;
2. the `packs/` folder of the Flux checkout. Everything in it except its
   README is git-ignored, so private packs never end up in a commit.

```sh
# one-off
FLUX_PACKS=/path/to/my_packs python3 -B app.py --example

# permanent: copy or link the pack
cp my_transformer_pack.py packs/

# check what was found and whether it loaded
python3 -B flux_cli.py packs
python3 -B flux_cli.py models
```

Packs are loaded once per process, on the first request for the model list.
Restart Flux after adding or editing a pack. A pack that fails to import or
register is reported by `flux_cli.py packs` (exit code 1) and skipped; any
model it registered before failing is removed again, and the built-in models
keep working. `FLUX_PACKS_DISABLE=1` starts Flux with built-in models only.

Design files and campaigns refer to models by id. Opening a file whose model
comes from a pack that is not installed names that pack (`<name>.passive`)
instead of guessing a substitute.

## Writing a pack

```python
PACK_NAME = 'my-transformers'      # optional, shown by `flux_cli.py packs`
PACK_VERSION = '1.0.0'             # optional
FLUX_PACK_API = 1                  # optional; must equal the API Flux provides

def register(flux):
    definition = {
        'id': 'my_coplanar_transformer',          # letters, digits, underscore
        'title': 'Coplanar transformer · 1:1',
        'description': 'Interleaved primary and secondary on one metal.',
        'parameter_schema': [
            {'name': 'inner_diameter', 'label': 'Inner opening diameter', 'part': 'body',
             'default': 100, 'min': 30, 'max': 1000, 'step': 0.1, 'unit': 'um'},
            {'name': 'width', 'label': 'Winding width', 'part': 'body',
             'default': 8, 'min': 0.1, 'max': 100, 'step': 0.1, 'unit': 'um'},
            # integers: 'integer': True; enums: 'options': [...]; booleans: 'type': 'boolean'
        ],
        'defaults': {'inner_diameter': 100, 'width': 8},
        'layer_roles': ['body', 'crossing'],      # metals the user selects
        # optional:
        'structures': [{'id': 'direct', 'title': 'Direct leads', 'description': '...'},
                       {'id': 'crossed', 'title': 'Crossed leads', 'description': '...'}],
        'emx_metrics': ['Lp', 'Ls', 'k', 'Qp', 'Qs'],   # default ['L', 'Q']
        'default_layers': {'body': 1, 'crossing': 2},   # position from the top metal, 1 = top
        'role_labels': {'crossing': 'Crossover metal'},
    }

    def build(parameters, layers, technology, variant):
        result = flux.screen_parameters(definition, parameters)   # defaults + range checks
        if result['errors']:
            return result
        b = flux.geometry.GeometryBuilder(result['parameters'], layers, technology, result)
        p = b.parameters
        # ... draw windings with b.add_path(points, width, layer, part, net, ...)
        #     and b.add_polygon(...); drop native vias with b.add_via_stack(...);
        #     append ports to b.geometry['ports'] (name, layer, bbox, net, kind,
        #     winding, endpoint 'positive'/'negative'/'center', access_direction).
        #     Winding/net names: 'L' for one winding, 'P' and 'S' for a transformer.
        if b.errors:
            return result
        return flux.geometry.postprocess_geometry(
            result, layers, technology, body_extent=outer_half_width,
            expected_windings=('P', 'S'))

    flux.register_model(definition, build)
```

The `flux` object passed to `register` provides:

| Attribute | Purpose |
| --- | --- |
| `register_model(definition, builder)` | Add a model. Ids must be unique; a duplicate raises `ValueError`. |
| `screen_parameters(definition, parameters)` | Merge defaults and range-check the body fields; returns an empty result in the common format. |
| `geometry` | The shared engine: `GeometryBuilder`, `postprocess_geometry`, `validate_geometry`, `polygon_distance`. |
| `technology` | Technology helpers (`drawing_grid`, `spacing_for`, ...). |
| `builtin_definitions`, `build_builtin` | Reuse or wrap the built-in differential inductor. |
| `pack_path`, `api_version` | The pack's own location and the API version (2). |

**Builder contract.** `build(parameters, layers, technology, variant)` receives
a private copy of the parameters, the selected metal for each role, and the
technology profile (offline JSON or the attached OA technology). `variant` is
the selected routing variant when the definition lists `structures`, otherwise
the model id. Return `{ok, errors, warnings, parameters, geometry}` where
`geometry` holds `polygons`, `vias`, `ports`, `bounds` and `metrics`.
`postprocess_geometry` adds the optional PGS/ring/ground routing (`pgs_extent` / `ring_extent` may be `None`: the size
follows the `body_extent` you pass, or `winding_extent`, the half width of the outermost turn, when body_extent also
covers leads outside the turns; a builder that needs the ring before that asks `builder._ring_extent()`), validates
the complete layout and sets `ok`. Report problems as
`{'part', 'code', 'message', 'fields'}`; use `b.rule_issue(...)` for checks
that should follow the user's *warn/strict* rule policy.

**EMX ports and winding names.** Give every signal port a `winding` name and
an `endpoint` (`positive`/`negative`, or `center` for a TAP). EMX extraction
uses these to compute differential L/Q per winding and the signed coupling `k`.
The winding names are fixed: use **`L`** for a single winding (metrics `L`,
`Q`) and **`P`** / **`S`** for the primary and secondary of a transformer
(metrics `Lp`, `Ls`, `Qp`, `Qs` and `k`). The same names go on the polygons'
`net` and into `expected_windings` (`['L']` or `('P', 'S')`). Other names
still generate and extract, but campaigns will not report L/Q/k for them.
Declare the matching `emx_metrics` in the definition.

**Example.** [`examples/packs/example_tapped_inductor.py`](../examples/packs/example_tapped_inductor.py)
is a complete, runnable pack. It registers a centre-tapped preset of the
built-in differential inductor with two lead variants, so it exercises variants, default
layers, role labels and EMX metrics without adding new geometry:

```sh
FLUX_PACKS=examples/packs python3 -B flux_cli.py packs
FLUX_PACKS=examples/packs python3 -B app.py --example
```

**Good practice.** Keep packs free of foundry data: read every rule and via
from the `technology` argument rather than hard-coding a process. Version your
pack with `PACK_VERSION`, and keep model ids stable, because saved designs and
campaigns refer to them. Packs are ordinary Python code that runs with your
user's permissions — install only packs you trust.

## Structure rules

`rules = {'hooks': {...}, 'tables': {...}}` (`structure_rules.py`).  A structure without a hook gets the core's
neutral answer (no option issue, no inferred values, TAP metal only with a centre TAP, symmetry `none`, no
constraints, no port layouts).

| Hook | Used by | Meaning |
| --- | --- | --- |
| `option_issue(p)` | check, generate, UI | option-combination issue `{code, message, fields}` or None |
| `inferred(p)` | normalize, form_values, UI | values a new design takes when it does not give them |
| `import_default(field, p)` | stored designs | value an `import_default` marker stands for (None: as written) |
| `migrate_design(design, strict)` | stored designs | rewrite a design of a former model id (`structures.LEGACY_MODELS`) |
| `tap_layer_required(p)`, `role_required(role, p)` | layers, UI | whether the design uses an optional metal role |
| `symmetry_tag(p)`, `structure_options(p)` | check, generate, campaigns | design-intent symmetry, drawing options |
| `pin_names`, `catalog_entry(definition, entry)`, `new_design_options()`, `tap_lead_resolution` | catalog, form rules | pins, options / combinations, new-design options |
| `constraints()` | form rules, eval | the option rules as `flux.rule_expr.v1` constraints in reason precedence |
| `gap_write_back_field(model, net, item)` | leg_gap_range | field a verified range end is written back to |
| `off_axis_tap(values)`, `routed_tap_sides(values, taps)`, `leg_reach_margin(values)`, `lateral_reach_margin(values)` | extent | TAP lead sides, leg reach, extra reach of lateral TAP leads |
| `size_extent(size, d, builds, get)` | passive registry | body size of the structure's own size kind |
| `routing_variants` (a list) | backend catalog | former routing variants `[{id, title, description}]` |
| `records_tap_landings(p)`, `em_dep_legacy_defaults` (a dict) | interface-file writer | TAP contacts taken back from an assembly; later fields left out of the EM hash at their defaults |
| `digest_legacy_defaults` (a dict) | `flux_api.design_digest` | later fields left out of the design digest at their defaults, so stored digests keep matching |
| `layer_defaults(tech, result, pick, anchor)`, `layer_defaults_model(p)`, `fixed_contract_roles` | default metals | the structure's metals |
| `automatic_roles` | default metals (`tap_metal.py`) | the metal roles (`crossing`, `tap`) for which another metal may take the place of a library default without room |
| `style_fields`, `style_inputs`, `style_note(style)`, `style_target(style, wanted)`, `fallback_fields`, `gui_labels`, `tap_note`, `tap_metal_inputs`, `legacy_required(p)`, `migration_notice(design)` | GUI | option controls of the Layout tab |
| `legacy_structure_axis()` | campaign history | rename of a former `structure` sweep axis |

`tables` adds entries to core tables while the structure is registered (`'module.NAME': addition`): reason codes and
precedence (`structures._REASONS`, `_REASON_PRECEDENCE`, read as `structures.REASONS` / `REASON_PRECEDENCE`), the
style defaults `field_applies` reads (`structures._STYLE_DEFAULTS`), form texts, groups, semantics, inconsistencies
and port layouts (`flux_form.*`), TAP cases, offset parameters and compat records (`flux_ds.*`) and switch style
fields (`passive_registry.STYLE_FIELDS`).  A dict is updated (`{'before': key, 'items': {...}}` puts the items in
front of the core key `key`, so the catalog keeps its key order); a list gets the addition first
(`{'rank': n, 'items': [...]}` orders several packs).  Every touched table is rebuilt from its core content whenever
the registered set changes.

## 中文说明

Flux 的每种绕组结构都由结构包注册。差分电感始终内置（核心旁的 `differential_pack.py`）；其他结构以结构包提供，
安装在 `builtin_packs/` 下。已安装的包在启动后首次读取模型或规则时按 `builtin_packs.ORDER` 的固定顺序
自动注册；目录顺序与 `catalog_sha256` 取决于这个顺序。结构专用规则（组合矩阵、对称性、TAP、旧文件迁移、表单约束、默认金属等）
可以放在单独的规则包（自己不提供结构，结构包在 `requires` 里引用它，缺少时报出包名），由各包经 `flux.register_rules` 注册（`structure_rules.py`），核心只按钩子分派。
外部结构包用 `FLUX_PACKS` 指定，在内置包之后加载（结构包 API 1 / 2）。

### 安装结构包

八角电感、共面变压器、层叠变压器和共用端变压器是现成的结构包，同样以 MIT 许可发布；下载链接、下载次数规则和校验和见 [README](../README.zh-CN.md#内置结构与结构包)，
那里链接的 Flux 子站上也有同样的文件。ZIP 不用解压，用 **More > Packs… > Install…** 或下面的命令安装，然后重启 Flux。
不要把解压后的文件夹复制到 `packs/`：其中三个包要放在 `builtin_packs/`，由 `install` 负责。

这三个包都需要 `winding_rules.passive`，各自的 ZIP 里都带了一份：

- 装第一个包时一起装上；之后再装别的包，已安装的那份会保留。版本不同也保留，只要在新包要求的范围内。
- 不在范围内时，`install` 会停下并说明需要哪个版本。这时用 `packs install NEW.zip --trust-code --force` 同时替换结构包和 `winding_rules`；
  如果另一个已安装的包还需要旧版本，则不做任何改动。
- 更新已安装的包也用同一条带 `--force` 的命令。界面里的 **Install…** 只能直接替换单个包的 ZIP，其余的先卸载旧包，或者用命令行。
- `packs remove` 卸载一个包，不影响其他包和 `winding_rules`；用到 `winding_rules` 的包都卸载后，才能卸载它。

安装、卸载和更新都在重启 Flux 后生效。设计文件按名称引用结构，对应的结构包装着时才能打开。

一条命令安装或卸载结构包：

```sh
python3 -B flux_cli.py packs install my_pack.zip --trust-code   # 安装结构包压缩包
python3 -B flux_cli.py packs list [--json]         # 全部结构包：id、版本、结构、依赖、错误
python3 -B flux_cli.py packs verify [ID]           # 校验已安装的结构包
python3 -B flux_cli.py packs remove ID             # 卸载
python3 -B flux_cli.py packs pack path/to/pack_dir # 把结构包目录打成可安装的 ZIP
```

结构包是一个 `*.py` 文件，或者一个含 `__init__.py` 的包目录。Flux 按以下顺序查找：

1. 环境变量 `FLUX_PACKS` 中的每一项（Linux/macOS 用 `:` 分隔，Windows 用 `;`）。每一项可以是结构包文件、包目录，或存放多个结构包的文件夹；
2. Flux 目录下的 `packs/` 文件夹。该文件夹中除 README 外的内容都被 git 忽略，私有结构包不会被误提交。

```sh
FLUX_PACKS=/path/to/my_packs python3 -B app.py --example   # 临时指定
cp my_transformer_pack.py packs/                            # 长期安装
python3 -B flux_cli.py packs                                # 查看加载结果
```

结构包在进程首次请求模型列表时加载一次，增加或修改后需重启 Flux。加载或注册失败的结构包会在 `flux_cli.py packs` 中报告（退出码 1）并被跳过；失败前已注册的模型会被撤回，内置模型不受影响。设置 `FLUX_PACKS_DISABLE=1` 只使用内置模型。设计文件和扫参记录按模型 id 引用结构；如果打开的文件所需结构包没有安装，Flux 会写明缺少哪个包（`<名>.passive`），不会自动换成别的结构。包清单 `pack.json` 的格式（`vco.pack.v2`）见上文英文部分；旧格式的 ZIP 仍可安装。

### 编写结构包

在模块中定义 `register(flux)`，并对每个模型调用 `flux.register_model(definition, builder)`。`definition` 必须包含 `id`、`title`、`description`、`parameter_schema`、`defaults`、`layer_roles`；可选 `structures`（走线变体）、`emx_metrics`（默认 `['L', 'Q']`，变压器可用 `['Lp', 'Ls', 'k', 'Qp', 'Qs']`）、`default_layers`（从顶层金属往下数的位置，1 为顶层）和 `role_labels`。

`builder(parameters, layers, technology, variant)` 先用 `flux.screen_parameters` 合并默认值并检查范围，再用 `flux.geometry.GeometryBuilder` 画绕组、放原生过孔、添加端口，最后返回 `flux.geometry.postprocess_geometry(...)` 的结果。端口要标明 `winding` 和 `endpoint`（`positive`/`negative`，抽头用 `center`），EMX 据此计算每个绕组的差分 L/Q 和绕组间的有符号耦合 k。绕组名是固定的：单绕组用 **`L`**（指标 `L`、`Q`），变压器初级/次级用 **`P`** / **`S`**（指标 `Lp`、`Ls`、`Qp`、`Qs`、`k`）；多边形的 `net` 和 `expected_windings` 也用同样的名字。用其他名字仍能生成和提取，但扫参结果里不会有 L/Q/k。完整的接口说明和代码模板见上文英文部分。

可运行示例：[`examples/packs/example_tapped_inductor.py`](../examples/packs/example_tapped_inductor.py)，它把内置差分电感包装成带中心抽头的预设，并提供两种引线变体：

```sh
FLUX_PACKS=examples/packs python3 -B app.py --example
```

建议：不要在结构包里写死工艺数据，所有规则和过孔都从 `technology` 参数读取；用 `PACK_VERSION` 标版本，并保持模型 id 稳定。结构包是普通 Python 代码，以当前用户权限运行，只安装可信来源的结构包。
