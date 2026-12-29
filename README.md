# AUR packages

[![Checks](https://github.com/ChrisTX/aur-packages/actions/workflows/check.yml/badge.svg)](https://github.com/ChrisTX/aur-packages/actions/workflows/check.yml)

The PKGBUILDs of the [Arch User Repository](https://aur.archlinux.org/) packages maintained by [ChrisTX](https://aur.archlinux.org/account/ChrisTX). They're developed in this repository, one top-level directory per package, and published to the AUR, which is where you install them from.

## PowerShell from source

The largest part of this repository builds PowerShell and its ecosystem entirely from source, on the source-built .NET of Arch Linux:

- `powershell` builds PowerShell and the modules it ships (PSReadLine, PSResourceGet, ThreadJob, …) from their upstream repositories, instead of taking them from the PowerShell Gallery.
- Its .NET dependencies are packages of their own, NuGet packages built from source (`dotnet-*`), installed as a local feed in `/usr/share/nuget/packages`.
- Assemblies are compiled ahead of time with ReadyToRun, and the packages build for `x86_64` and `aarch64`.
- The editor services, the VS Code extension, DSC v3, MMI and Pester 4 are built from source as well.

Building all of that takes a while. Selector packages let you pick prebuilt parts instead, without changing the PKGBUILDs:

| Install first | to build with |
| --- | --- |
| `dotnet-build-deps` (default for .NET 11) | the source-built current .NET of Arch Linux (`dotnet-sdk`, .NET 11) and its artifacts: stands in for `dotnet-build-deps-11.0`, for `powershell` and `powershell-preview` |
| `dotnet-build-deps-10.0` (default for .NET 10) | the source-built .NET 10 of Arch Linux (`dotnet-sdk-10.0`) and its artifacts, for `powershell-lts`, the editor services and the libraries |
| `dotnet-build-deps-11.0-bin` | Microsoft's .NET 11 (`dotnet-sdk-bin`) and the packages of .NET from nuget.org, e.g. on Arch Linux ARM |
| `dotnet-build-deps-10.0-bin` | Microsoft's .NET: the SDK of the current .NET (`dotnet-sdk-bin`) with the runtimes of .NET 10, and the packages of .NET from nuget.org, e.g. on Arch Linux ARM |
| `powershell-build-deps` (default) | the libraries of this repository, built from source |
| `powershell-build-deps-bin` | the libraries from nuget.org |

## pkgkiln

The repository's tooling is a package builder of its own, for its packages and any others of the AUR. pkgkiln keeps them in a local pacman repository, so pacman installs them like Arch Linux's:

- One command, `pkgkiln sync`, upgrades all of them: it shows what changed in each AUR package before anything is built, and signs what it built with your key.
- Everything is built in clean chroots, by a build user of its own, so an AUR package's code never runs as you or as root on your system.
- It rebuilds what an update of Arch Linux would break, before you install the update.
- It can build ahead of time on a timer, show what there is to do in the tray, and serve the repository to your other machines.

```bash
pkgkiln sync powershell yay
```

```bash
pkgkiln up
```

The first adds packages, the second upgrades them and the system. **[Setting up pkgkiln](docs/setup.md)** goes through the installation step by step; [the design](docs/design/library.md) explains how it works.

## Installing

With pkgkiln (see above), an AUR helper, e.g. `paru -S powershell`, or by hand:

```bash
git clone https://aur.archlinux.org/powershell.git
cd powershell
makepkg -si
```

## Packages

### PowerShell

| Package | Description | AUR |
| --- | --- | --- |
| [powershell](https://aur.archlinux.org/packages/powershell) | A cross-platform automation and configuration tool/framework | [![AUR version](https://img.shields.io/aur/version/powershell?label=)](https://aur.archlinux.org/packages/powershell) |
| [powershell-build-deps](https://aur.archlinux.org/packages/powershell-build-deps) | Libraries PowerShell builds against, built from source (meta package) | [![AUR version](https://img.shields.io/aur/version/powershell-build-deps?label=)](https://aur.archlinux.org/packages/powershell-build-deps) |
| [powershell-build-deps-bin](https://aur.archlinux.org/pkgbase/powershell-build-deps-bin) (`powershell-build-deps-bin`, `powershell-editor-services-build-deps-bin`) | Lets PowerShell build against the libraries from nuget.org instead of building them from source (meta package) | [![AUR version](https://img.shields.io/aur/version/powershell-build-deps-bin?label=)](https://aur.archlinux.org/packages/powershell-build-deps-bin) |
| [powershell-dsc](https://aur.archlinux.org/packages/powershell-dsc) | Microsoft Desired State Configuration v3 platform | [![AUR version](https://img.shields.io/aur/version/powershell-dsc?label=)](https://aur.archlinux.org/packages/powershell-dsc) |
| [powershell-editor-services](https://aur.archlinux.org/packages/powershell-editor-services) | A common platform for PowerShell development support in any editor or application | [![AUR version](https://img.shields.io/aur/version/powershell-editor-services?label=)](https://aur.archlinux.org/packages/powershell-editor-services) |
| [powershell-editor-services-build-deps](https://aur.archlinux.org/packages/powershell-editor-services-build-deps) | Libraries the PowerShell editor services build against, built from source (meta package) | [![AUR version](https://img.shields.io/aur/version/powershell-editor-services-build-deps?label=)](https://aur.archlinux.org/packages/powershell-editor-services-build-deps) |
| [powershell-lts](https://aur.archlinux.org/packages/powershell-lts) | A cross-platform automation and configuration tool/framework (LTS release) | [![AUR version](https://img.shields.io/aur/version/powershell-lts?label=)](https://aur.archlinux.org/packages/powershell-lts) |
| [powershell-mmi](https://aur.archlinux.org/packages/powershell-mmi) | Microsoft.Management.Infrastructure (MMI) for PowerShell, built from its open source code | [![AUR version](https://img.shields.io/aur/version/powershell-mmi?label=)](https://aur.archlinux.org/packages/powershell-mmi) |
| [powershell-mmi-bin](https://aur.archlinux.org/packages/powershell-mmi-bin) | Microsoft.Management.Infrastructure (MMI) for PowerShell, Microsoft's build | [![AUR version](https://img.shields.io/aur/version/powershell-mmi-bin?label=)](https://aur.archlinux.org/packages/powershell-mmi-bin) |
| [powershell-pester](https://aur.archlinux.org/packages/powershell-pester) | Test and mock framework for PowerShell, Pester | [![AUR version](https://img.shields.io/aur/version/powershell-pester?label=)](https://aur.archlinux.org/packages/powershell-pester) |
| [powershell-pester-4](https://aur.archlinux.org/packages/powershell-pester-4) | Test and mock framework for PowerShell, Pester (version 4) | [![AUR version](https://img.shields.io/aur/version/powershell-pester-4?label=)](https://aur.archlinux.org/packages/powershell-pester-4) |
| [powershell-platyps](https://aur.archlinux.org/packages/powershell-platyps) | Writes PowerShell external help in markdown, platyPS (version 0) | [![AUR version](https://img.shields.io/aur/version/powershell-platyps?label=)](https://aur.archlinux.org/packages/powershell-platyps) |
| [powershell-powershellget-v3](https://aur.archlinux.org/packages/powershell-powershellget-v3) | PowerShellGet v3, the compatibility module mapping PowerShellGet 2.x cmdlets onto PSResourceGet | [![AUR version](https://img.shields.io/aur/version/powershell-powershellget-v3?label=)](https://aur.archlinux.org/packages/powershell-powershellget-v3) |
| [powershell-preview](https://aur.archlinux.org/packages/powershell-preview) | A cross-platform automation and configuration tool/framework (preview release) | [![AUR version](https://img.shields.io/aur/version/powershell-preview?label=)](https://aur.archlinux.org/packages/powershell-preview) |
| [powershell-pstoml](https://aur.archlinux.org/packages/powershell-pstoml) | TOML parser and writer for PowerShell, PSToml | [![AUR version](https://img.shields.io/aur/version/powershell-pstoml?label=)](https://aur.archlinux.org/packages/powershell-pstoml) |
| [powershell-yayaml](https://aur.archlinux.org/packages/powershell-yayaml) | YAML parser and writer for PowerShell, Yayaml | [![AUR version](https://img.shields.io/aur/version/powershell-yayaml?label=)](https://aur.archlinux.org/packages/powershell-yayaml) |
| [vscode-powershell](https://aur.archlinux.org/pkgbase/vscode-powershell) (`code-powershell`, `visual-studio-code-bin-powershell`, `vscodium-powershell`, `vscodium-bin-powershell`) | PowerShell extension for Visual Studio Code, using powershell-editor-services | [![AUR version](https://img.shields.io/aur/version/code-powershell?label=)](https://aur.archlinux.org/packages/code-powershell) |

### .NET

| Package | Description | AUR |
| --- | --- | --- |
| [dotnet-azure-core](https://aur.archlinux.org/packages/dotnet-azure-core) | Shared primitives, abstractions and helpers for .NET Azure SDK client libraries, Azure.Core (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-azure-core?label=)](https://aur.archlinux.org/packages/dotnet-azure-core) |
| [dotnet-azure-identity](https://aur.archlinux.org/packages/dotnet-azure-identity) | Microsoft Entra ID token authentication for the Azure SDK for .NET, Azure.Identity (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-azure-identity?label=)](https://aur.archlinux.org/packages/dotnet-azure-identity) |
| [dotnet-build-deps](https://aur.archlinux.org/packages/dotnet-build-deps) | Build dependencies of the .NET packages from the current source-built .NET of Arch Linux (meta package) | [![AUR version](https://img.shields.io/aur/version/dotnet-build-deps?label=)](https://aur.archlinux.org/packages/dotnet-build-deps) |
| [dotnet-build-deps-10.0](https://aur.archlinux.org/packages/dotnet-build-deps-10.0) | Build dependencies of the .NET packages from the source-built .NET 10.0 of Arch Linux (meta package) | [![AUR version](https://img.shields.io/aur/version/dotnet-build-deps-10.0?label=)](https://aur.archlinux.org/packages/dotnet-build-deps-10.0) |
| [dotnet-build-deps-10.0-bin](https://aur.archlinux.org/packages/dotnet-build-deps-10.0-bin) | Build dependencies of the .NET 10.0 packages from Microsoft's build of .NET and nuget.org (meta package) | [![AUR version](https://img.shields.io/aur/version/dotnet-build-deps-10.0-bin?label=)](https://aur.archlinux.org/packages/dotnet-build-deps-10.0-bin) |
| [dotnet-build-deps-11.0-bin](https://aur.archlinux.org/packages/dotnet-build-deps-11.0-bin) | Build dependencies of the .NET packages from Microsoft's build of .NET 11.0 and nuget.org (meta package) | [![AUR version](https://img.shields.io/aur/version/dotnet-build-deps-11.0-bin?label=)](https://aur.archlinux.org/packages/dotnet-build-deps-11.0-bin) |
| [dotnet-gherkin-5](https://aur.archlinux.org/packages/dotnet-gherkin-5) | Parser for the Gherkin language of Cucumber, Gherkin (NuGet package, version 5) | [![AUR version](https://img.shields.io/aur/version/dotnet-gherkin-5?label=)](https://aur.archlinux.org/packages/dotnet-gherkin-5) |
| [dotnet-humanizer-core-2](https://aur.archlinux.org/packages/dotnet-humanizer-core-2) | Turns strings, type names, enum fields and dates into a human friendly format, 2.x (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-humanizer-core-2?label=)](https://aur.archlinux.org/packages/dotnet-humanizer-core-2) |
| [dotnet-json-more-net-2](https://aur.archlinux.org/packages/dotnet-json-more-net-2) | Extended functionality for System.Text.Json, 2.x (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-json-more-net-2?label=)](https://aur.archlinux.org/packages/dotnet-json-more-net-2) |
| [dotnet-jsonpointer-net-5](https://aur.archlinux.org/packages/dotnet-jsonpointer-net-5) | JSON Pointer built on System.Text.Json, 5.x (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-jsonpointer-net-5?label=)](https://aur.archlinux.org/packages/dotnet-jsonpointer-net-5) |
| [dotnet-jsonschema-net-7](https://aur.archlinux.org/packages/dotnet-jsonschema-net-7) | JSON Schema built on System.Text.Json, 7.x (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-jsonschema-net-7?label=)](https://aur.archlinux.org/packages/dotnet-jsonschema-net-7) |
| [dotnet-markdig](https://aur.archlinux.org/packages/dotnet-markdig) | Fast, powerful, CommonMark compliant, extensible Markdown processor for .NET (NuGet packages) | [![AUR version](https://img.shields.io/aur/version/dotnet-markdig?label=)](https://aur.archlinux.org/packages/dotnet-markdig) |
| [dotnet-mediatr-12](https://aur.archlinux.org/packages/dotnet-mediatr-12) | Simple mediator implementation in .NET, MediatR 12 and MediatR.Contracts (NuGet packages) | [![AUR version](https://img.shields.io/aur/version/dotnet-mediatr-12?label=)](https://aur.archlinux.org/packages/dotnet-mediatr-12) |
| [dotnet-microsoft-identity-client](https://aur.archlinux.org/packages/dotnet-microsoft-identity-client) | Microsoft Authentication Library for .NET (MSAL.NET), Microsoft.Identity.Client and its extensions (NuGet packages) | [![AUR version](https://img.shields.io/aur/version/dotnet-microsoft-identity-client?label=)](https://aur.archlinux.org/packages/dotnet-microsoft-identity-client) |
| [dotnet-nerdbank-streams](https://aur.archlinux.org/packages/dotnet-nerdbank-streams) | Streams for full duplex in-proc communication, wrap a WebSocket, split a stream into multiple channels, Nerdbank.Streams (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-nerdbank-streams?label=)](https://aur.archlinux.org/packages/dotnet-nerdbank-streams) |
| [dotnet-newtonsoft-json](https://aur.archlinux.org/packages/dotnet-newtonsoft-json) | Popular high-performance JSON framework for .NET (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-newtonsoft-json?label=)](https://aur.archlinux.org/packages/dotnet-newtonsoft-json) |
| [dotnet-omnisharp-extensions](https://aur.archlinux.org/packages/dotnet-omnisharp-extensions) | Language Server Protocol and Debug Adapter Protocol for .NET, OmniSharp.Extensions.* (NuGet packages) | [![AUR version](https://img.shields.io/aur/version/dotnet-omnisharp-extensions?label=)](https://aur.archlinux.org/packages/dotnet-omnisharp-extensions) |
| [dotnet-pluralize-net](https://aur.archlinux.org/packages/dotnet-pluralize-net) | Pluralise or singularise any English word, Pluralize.NET (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-pluralize-net?label=)](https://aur.archlinux.org/packages/dotnet-pluralize-net) |
| [dotnet-powershellstandard-library](https://aur.archlinux.org/packages/dotnet-powershellstandard-library) | Reference assembly for PowerShell modules that run on Windows PowerShell 5.1 and PowerShell 7 (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-powershellstandard-library?label=)](https://aur.archlinux.org/packages/dotnet-powershellstandard-library) |
| [dotnet-roslyn](https://aur.archlinux.org/packages/dotnet-roslyn) | The .NET Compiler Platform for C#, Microsoft.CodeAnalysis.Common and .CSharp (NuGet packages) | [![AUR version](https://img.shields.io/aur/version/dotnet-roslyn?label=)](https://aur.archlinux.org/packages/dotnet-roslyn) |
| [dotnet-source-build-reference-packages](https://aur.archlinux.org/packages/dotnet-source-build-reference-packages) | Reference, targeting and text-only NuGet packages of .NET's source build (SBRP), e.g. NETStandard.Library | [![AUR version](https://img.shields.io/aur/version/dotnet-source-build-reference-packages?label=)](https://aur.archlinux.org/packages/dotnet-source-build-reference-packages) |
| [dotnet-source-build-reference-packages-10.0](https://aur.archlinux.org/packages/dotnet-source-build-reference-packages-10.0) | Reference, targeting and text-only NuGet packages of .NET's source build (SBRP), e.g. NETStandard.Library (.NET 10.0) | [![AUR version](https://img.shields.io/aur/version/dotnet-source-build-reference-packages-10.0?label=)](https://aur.archlinux.org/packages/dotnet-source-build-reference-packages-10.0) |
| [dotnet-system-clientmodel](https://aur.archlinux.org/packages/dotnet-system-clientmodel) | Building blocks for .NET clients that call cloud services, System.ClientModel (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-system-clientmodel?label=)](https://aur.archlinux.org/packages/dotnet-system-clientmodel) |
| [dotnet-system-data-sqlclient](https://aur.archlinux.org/packages/dotnet-system-data-sqlclient) | The legacy SQL Server data provider for .NET, System.Data.SqlClient (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-system-data-sqlclient?label=)](https://aur.archlinux.org/packages/dotnet-system-data-sqlclient) |
| [dotnet-system-io-ports-native](https://aur.archlinux.org/packages/dotnet-system-io-ports-native) | Native library of System.IO.Ports for .NET on Linux, runtime.linux-*.runtime.native.System.IO.Ports (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-system-io-ports-native?label=)](https://aur.archlinux.org/packages/dotnet-system-io-ports-native) |
| [dotnet-system-io-ports-native-10.0](https://aur.archlinux.org/packages/dotnet-system-io-ports-native-10.0) | Native library of System.IO.Ports for .NET on Linux, runtime.linux-*.runtime.native.System.IO.Ports (NuGet package) (.NET 10.0) | [![AUR version](https://img.shields.io/aur/version/dotnet-system-io-ports-native-10.0?label=)](https://aur.archlinux.org/packages/dotnet-system-io-ports-native-10.0) |
| [dotnet-system-reactive](https://aur.archlinux.org/packages/dotnet-system-reactive) | Reactive Extensions (Rx) for .NET, System.Reactive (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-system-reactive?label=)](https://aur.archlinux.org/packages/dotnet-system-reactive) |
| [dotnet-tomlyn](https://aur.archlinux.org/packages/dotnet-tomlyn) | TOML parser, validator and authoring library for .NET (NuGet packages) | [![AUR version](https://img.shields.io/aur/version/dotnet-tomlyn?label=)](https://aur.archlinux.org/packages/dotnet-tomlyn) |
| [dotnet-vs-threading](https://aur.archlinux.org/packages/dotnet-vs-threading) | Async synchronisation primitives, async collections, TPL and dataflow extensions, Microsoft.VisualStudio.Threading.Only (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-vs-threading?label=)](https://aur.archlinux.org/packages/dotnet-vs-threading) |
| [dotnet-vs-validation](https://aur.archlinux.org/packages/dotnet-vs-validation) | Common input validation and state verification utility methods, Microsoft.VisualStudio.Validation (NuGet package) | [![AUR version](https://img.shields.io/aur/version/dotnet-vs-validation?label=)](https://aur.archlinux.org/packages/dotnet-vs-validation) |
| [dotnet-wcf](https://aur.archlinux.org/packages/dotnet-wcf) | WCF client libraries for .NET, System.ServiceModel.* and System.Web.Services.Description (NuGet packages) | [![AUR version](https://img.shields.io/aur/version/dotnet-wcf?label=)](https://aur.archlinux.org/packages/dotnet-wcf) |
| [dotnet-yamldotnet](https://aur.archlinux.org/packages/dotnet-yamldotnet) | YAML library for .NET (NuGet packages) | [![AUR version](https://img.shields.io/aur/version/dotnet-yamldotnet?label=)](https://aur.archlinux.org/packages/dotnet-yamldotnet) |

### SourceMod

Metamod:Source, SourceMod and their plugins and extensions for Source engine game servers, built from source against the system's libraries, with the Source SDKs and AMBuild they build with.

| Package | Description | AUR |
| --- | --- | --- |
| [ambuild](https://aur.archlinux.org/packages/ambuild) | AlliedModders' build system, used by SourceMod, SourcePawn and Metamod:Source | [![AUR version](https://img.shields.io/aur/version/ambuild?label=)](https://aur.archlinux.org/packages/ambuild) |
| [hl2sdk](https://aur.archlinux.org/packages/hl2sdk) | Source SDKs of the games Metamod:Source and SourceMod support, with their static libraries built from source (a build dependency) | [![AUR version](https://img.shields.io/aur/version/hl2sdk?label=)](https://aur.archlinux.org/packages/hl2sdk) |
| [lib32-jansson](https://aur.archlinux.org/packages/lib32-jansson) | C library for encoding, decoding and manipulating JSON data (32-bit) | [![AUR version](https://img.shields.io/aur/version/lib32-jansson?label=)](https://aur.archlinux.org/packages/lib32-jansson) |
| [lib32-libmaxminddb](https://aur.archlinux.org/packages/lib32-libmaxminddb) | MaxMindDB GeoIP2 database library (32-bit) | [![AUR version](https://img.shields.io/aur/version/lib32-libmaxminddb?label=)](https://aur.archlinux.org/packages/lib32-libmaxminddb) |
| [lib32-mariadb-connector-c](https://aur.archlinux.org/packages/lib32-mariadb-connector-c) | MariaDB Connector/C, the client library of MariaDB (32-bit) | [![AUR version](https://img.shields.io/aur/version/lib32-mariadb-connector-c?label=)](https://aur.archlinux.org/packages/lib32-mariadb-connector-c) |
| [lib32-postgresql-libs](https://aur.archlinux.org/packages/lib32-postgresql-libs) | PostgreSQL's client library, libpq, with its OAuth module (32-bit) | [![AUR version](https://img.shields.io/aur/version/lib32-postgresql-libs?label=)](https://aur.archlinux.org/packages/lib32-postgresql-libs) |
| [metamod-source](https://aur.archlinux.org/pkgbase/metamod-source) (`metamod-source`, `metamod-source-src`) | Metamod:Source, the plugin loader of SourceMod, for Source engine game servers, for the games of hl2sdk with Linux servers (the addons folder of a server) | [![AUR version](https://img.shields.io/aur/version/metamod-source?label=)](https://aur.archlinux.org/packages/metamod-source) |
| [metamod-source-dev](https://aur.archlinux.org/pkgbase/metamod-source-dev) (`metamod-source-dev`, `metamod-source-dev-src`) | Metamod:Source, a plugin loader for Source engine game servers (development builds) | [![AUR version](https://img.shields.io/aur/version/metamod-source-dev?label=)](https://aur.archlinux.org/packages/metamod-source-dev) |
| [smrunner](https://aur.archlinux.org/packages/smrunner) | Tests of SourceMod plugins and extensions without a game server, in SourceMod's own logic library and SourcePawn VM | [![AUR version](https://img.shields.io/aur/version/smrunner?label=)](https://aur.archlinux.org/packages/smrunner) |
| [sourcebans-pp](https://aur.archlinux.org/pkgbase/sourcebans-pp) (`sourcebans-pp`, `sourcemod-sourcebans-pp`) | SourceBans++, the admin, ban and communication management of SourceMod game servers | [![AUR version](https://img.shields.io/aur/version/sourcebans-pp?label=)](https://aur.archlinux.org/packages/sourcebans-pp) |
| [sourcemod](https://aur.archlinux.org/pkgbase/sourcemod) (`sourcemod`, `sourcemod-scripting`, `sourcemod-src`) | SourceMod, the scripting and administration platform for Source engine game servers | [![AUR version](https://img.shields.io/aur/version/sourcemod?label=)](https://aur.archlinux.org/packages/sourcemod) |
| [sourcemod-dev](https://aur.archlinux.org/pkgbase/sourcemod-dev) (`sourcemod-dev`, `sourcemod-dev-scripting`, `sourcemod-dev-src`) | SourceMod, the scripting and administration platform for Source engine game servers (development builds) | [![AUR version](https://img.shields.io/aur/version/sourcemod-dev?label=)](https://aur.archlinux.org/packages/sourcemod-dev) |
| [sourcemod-advertisements](https://aur.archlinux.org/packages/sourcemod-advertisements) | Advertisements, a SourceMod plugin displaying messages on game servers (in the addons folder of sourcemod) | [![AUR version](https://img.shields.io/aur/version/sourcemod-advertisements?label=)](https://aur.archlinux.org/packages/sourcemod-advertisements) |
| [sourcemod-multicolors](https://aur.archlinux.org/packages/sourcemod-multicolors) | Multi-Colors, SourceMod include files for coloured chat messages in any game (Colors and More Colors) | [![AUR version](https://img.shields.io/aur/version/sourcemod-multicolors?label=)](https://aur.archlinux.org/packages/sourcemod-multicolors) |
| [sourcemod-smjansson](https://aur.archlinux.org/packages/sourcemod-smjansson) | SMJansson, a JSON extension of SourceMod (in the addons folder of sourcemod) | [![AUR version](https://img.shields.io/aur/version/sourcemod-smjansson?label=)](https://aur.archlinux.org/packages/sourcemod-smjansson) |
| [sourcemod-sourcebans-pp-discord-forward](https://aur.archlinux.org/packages/sourcemod-sourcebans-pp-discord-forward) | SourceBans++ Discord Forward, a SourceMod plugin forwarding bans, comms blocks and reports to Discord webhooks | [![AUR version](https://img.shields.io/aur/version/sourcemod-sourcebans-pp-discord-forward?label=)](https://aur.archlinux.org/packages/sourcemod-sourcebans-pp-discord-forward) |
| [sourcemod-steamworks](https://aur.archlinux.org/packages/sourcemod-steamworks) | SteamWorks, a SourceMod extension exposing Steamworks functions (in the addons folder of sourcemod) | [![AUR version](https://img.shields.io/aur/version/sourcemod-steamworks?label=)](https://aur.archlinux.org/packages/sourcemod-steamworks) |

### Other

| Package | Description | AUR |
| --- | --- | --- |
| [cockpit-session-recording](https://aur.archlinux.org/packages/cockpit-session-recording) | Cockpit UI for session recording | [![AUR version](https://img.shields.io/aur/version/cockpit-session-recording?label=)](https://aur.archlinux.org/packages/cockpit-session-recording) |
| [crossplane-gixy](https://aur.archlinux.org/packages/crossplane-gixy) | Reliable and fast NGINX configuration file parser | [![AUR version](https://img.shields.io/aur/version/crossplane-gixy?label=)](https://aur.archlinux.org/packages/crossplane-gixy) |
| [crowdsec-nginx-bouncer](https://aur.archlinux.org/packages/crowdsec-nginx-bouncer) | CrowdSec bouncer for Nginx | [![AUR version](https://img.shields.io/aur/version/crowdsec-nginx-bouncer?label=)](https://aur.archlinux.org/packages/crowdsec-nginx-bouncer) |
| [cryptpad](https://aur.archlinux.org/packages/cryptpad) | Realtime collaborative visual editor with zero knowledge server | [![AUR version](https://img.shields.io/aur/version/cryptpad?label=)](https://aur.archlinux.org/packages/cryptpad) |
| [cryptpad-sso](https://aur.archlinux.org/packages/cryptpad-sso) | SSO plugin for Cryptpad | [![AUR version](https://img.shields.io/aur/version/cryptpad-sso?label=)](https://aur.archlinux.org/packages/cryptpad-sso) |
| [download-with-kget-native-git](https://aur.archlinux.org/packages/download-with-kget-native-git) | KGet extension native handler | [![AUR version](https://img.shields.io/aur/version/download-with-kget-native-git?label=)](https://aur.archlinux.org/packages/download-with-kget-native-git) |
| [ergochat](https://aur.archlinux.org/packages/ergochat) | Modern IRC server written in Go | [![AUR version](https://img.shields.io/aur/version/ergochat?label=)](https://aur.archlinux.org/packages/ergochat) |
| [ergochat-dnsbl](https://aur.archlinux.org/packages/ergochat-dnsbl) | DNSBL plugin for the IRC server Ergo | [![AUR version](https://img.shields.io/aur/version/ergochat-dnsbl?label=)](https://aur.archlinux.org/packages/ergochat-dnsbl) |
| [ergochat-ldap](https://aur.archlinux.org/packages/ergochat-ldap) | LDAP plugin for the IRC server Ergo | [![AUR version](https://img.shields.io/aur/version/ergochat-ldap?label=)](https://aur.archlinux.org/packages/ergochat-ldap) |
| [flarectl](https://aur.archlinux.org/packages/flarectl) | CLI application for interacting with a Cloudflare account | [![AUR version](https://img.shields.io/aur/version/flarectl?label=)](https://aur.archlinux.org/packages/flarectl) |
| [flarectl-bin](https://aur.archlinux.org/packages/flarectl-bin) | CLI application for interacting with a Cloudflare account | [![AUR version](https://img.shields.io/aur/version/flarectl-bin?label=)](https://aur.archlinux.org/packages/flarectl-bin) |
| [fortitude](https://aur.archlinux.org/packages/fortitude) | Fortran linter, inspired by (and built upon) Ruff | [![AUR version](https://img.shields.io/aur/version/fortitude?label=)](https://aur.archlinux.org/packages/fortitude) |
| [ghidra-mcp](https://aur.archlinux.org/packages/ghidra-mcp) | MCP server for Ghidra: a Ghidra extension with an HTTP API for reverse engineering, and the MCP bridge to it | [![AUR version](https://img.shields.io/aur/version/ghidra-mcp?label=)](https://aur.archlinux.org/packages/ghidra-mcp) |
| [ghidra-mcp-git](https://aur.archlinux.org/packages/ghidra-mcp-git) | MCP server for Ghidra: a Ghidra extension with an HTTP API for reverse engineering, and the MCP bridge to it (development version) | [![AUR version](https://img.shields.io/aur/version/ghidra-mcp-git?label=)](https://aur.archlinux.org/packages/ghidra-mcp-git) |
| [gotlsaflare](https://aur.archlinux.org/packages/gotlsaflare) | Update TLSA DANE records on Cloudflare from X509 certificate | [![AUR version](https://img.shields.io/aur/version/gotlsaflare?label=)](https://aur.archlinux.org/packages/gotlsaflare) |
| [ircdog](https://aur.archlinux.org/packages/ircdog) | Tool for sending and receiving raw IRC protocol lines | [![AUR version](https://img.shields.io/aur/version/ircdog?label=)](https://aur.archlinux.org/packages/ircdog) |
| [ltex-ls-plus](https://aur.archlinux.org/packages/ltex-ls-plus) | Language server for LanguageTool with support for LaTeX, Markdown, and others | [![AUR version](https://img.shields.io/aur/version/ltex-ls-plus?label=)](https://aur.archlinux.org/packages/ltex-ls-plus) |
| [modsecurity-crs](https://aur.archlinux.org/packages/modsecurity-crs) | OWASP ModSecurity Core Rule Set | [![AUR version](https://img.shields.io/aur/version/modsecurity-crs?label=)](https://aur.archlinux.org/packages/modsecurity-crs) |
| [mogui](https://aur.archlinux.org/packages/mogui) | Graphical user interface for Environment Modules | [![AUR version](https://img.shields.io/aur/version/mogui?label=)](https://aur.archlinux.org/packages/mogui) |
| [nginx-language-server](https://aur.archlinux.org/packages/nginx-language-server) | Language Server for nginx.conf | [![AUR version](https://img.shields.io/aur/version/nginx-language-server?label=)](https://aur.archlinux.org/packages/nginx-language-server) |
| [nginx-mod-lua](https://aur.archlinux.org/packages/nginx-mod-lua) | Lua scripting for nginx: the ngx_http_lua module of OpenResty, built for Arch Linux's nginx | [![AUR version](https://img.shields.io/aur/version/nginx-mod-lua?label=)](https://aur.archlinux.org/packages/nginx-mod-lua) |
| [python-a2s](https://aur.archlinux.org/packages/python-a2s) | Python package for querying Source and GoldSource servers | [![AUR version](https://img.shields.io/aur/version/python-a2s?label=)](https://aur.archlinux.org/packages/python-a2s) |
| [python-flask-smorest](https://aur.archlinux.org/packages/python-flask-smorest) | Flask/Marshmallow-based REST API framework | [![AUR version](https://img.shields.io/aur/version/python-flask-smorest?label=)](https://aur.archlinux.org/packages/python-flask-smorest) |
| [python-ghidra-stubs](https://aur.archlinux.org/packages/python-ghidra-stubs) | PEP 561 type stubs of the Ghidra API, from the ghidra package | [![AUR version](https://img.shields.io/aur/version/python-ghidra-stubs?label=)](https://aur.archlinux.org/packages/python-ghidra-stubs) |
| [python-pyghidra](https://aur.archlinux.org/packages/python-pyghidra) | Native CPython for Ghidra, from the ghidra package | [![AUR version](https://img.shields.io/aur/version/python-pyghidra?label=)](https://aur.archlinux.org/packages/python-pyghidra) |
| [sogo](https://aur.archlinux.org/packages/sogo) | Groupware server with a web interface for mail, calendars and contacts, CalDAV, CardDAV and ActiveSync | [![AUR version](https://img.shields.io/aur/version/sogo?label=)](https://aur.archlinux.org/packages/sogo) |
| [sogo6-server](https://aur.archlinux.org/packages/sogo6-server) | API server of SOGo 6, the groupware for mail, calendars and contacts (alpha, not for production) | [![AUR version](https://img.shields.io/aur/version/sogo6-server?label=)](https://aur.archlinux.org/packages/sogo6-server) |
| [sogo6-ui](https://aur.archlinux.org/packages/sogo6-ui) | Web interface of SOGo 6, the groupware for mail, calendars and contacts (alpha, not for production) | [![AUR version](https://img.shields.io/aur/version/sogo6-ui?label=)](https://aur.archlinux.org/packages/sogo6-ui) |
| [sope](https://aur.archlinux.org/packages/sope) | Application server and libraries of SOGo, the groupware server | [![AUR version](https://img.shields.io/aur/version/sope?label=)](https://aur.archlinux.org/packages/sope) |
| [tcos-pkcs11](https://aur.archlinux.org/packages/tcos-pkcs11) | PKCS#11 driver for TeleSec TCOS smartcards | [![AUR version](https://img.shields.io/aur/version/tcos-pkcs11?label=)](https://aur.archlinux.org/packages/tcos-pkcs11) |
| [tlog](https://aur.archlinux.org/packages/tlog) | Terminal I/O logger | [![AUR version](https://img.shields.io/aur/version/tlog?label=)](https://aur.archlinux.org/packages/tlog) |

### Not on the AUR

Packages built here for our own use, with `pkgkiln build`, and never published to the AUR.

`packages/local/` has packages of ours that aren't (or aren't yet) ours to publish:

| Package | Description | Why |
| --- | --- | --- |
| [apparmor-profiles-extra](packages/local/apparmor-profiles-extra) | AppArmor profiles for strongSwan and Unbound, which neither AppArmor nor apparmor.d has | Ours, for our servers: charon-systemd with its updown script, swanctl and unbound, in complain mode until they've proven themselves there; then a candidate for apparmor.d |
| [apparmor.d](packages/local/apparmor.d) | Full set of AppArmor profiles | The [AUR package](https://aur.archlinux.org/packages/apparmor.d) at the same release, built to compile together with AppArmor's own profiles and torbrowser-launcher's, which its check makes sure of |
| [arch-manwarn](packages/local/arch-manwarn) | Rust-based pacman hook that blocks updates if unread Arch News posts require manual intervention | A fix of the [AUR package](https://aur.archlinux.org/packages/arch-manwarn), whose 1.4.1 fails to build against OpenSSL 4: upstream's 1.4.2, which supports it |
| [lemminx](packages/local/lemminx) | Eclipse XML language server | A fix of the [AUR package](https://aur.archlinux.org/packages/lemminx), whose tests fail where something listens on port 8080: they use a port that refuses connections |
| [lfortran](packages/local/lfortran) | Modern interactive LLVM-based Fortran compiler | A fix of the [AUR package](https://aur.archlinux.org/packages/lfortran), which fails to link against Arch Linux's llvm since 23.1.7-2: built with clang, with runtime stack traces, tested with upstream's tests |
| [libwbxml](packages/local/libwbxml) | Library and tools to parse, encode and handle WBXML documents | An update of the [AUR package](https://aur.archlinux.org/packages/libwbxml) without its CMake configuration in /cmake, for sogo; its adoption request is pending |
| [lua-cjson](packages/local/lua-cjson) | Fast JSON encoding and decoding for LuaJIT: OpenResty's lua-cjson | Takes the place of lua51-cjson of the [AUR package](https://aur.archlinux.org/pkgbase/lua-cjson), at the same release: built against OpenResty's LuaJIT, for nginx-mod-lua, and tested with upstream's tests |
| [lua-resty-core](packages/local/lua-resty-core) | The Lua API of OpenResty's ngx_http_lua module, implemented with LuaJIT's FFI | An update of the [AUR package](https://aur.archlinux.org/packages/lua-resty-core) (0.1.32R1, for lua-nginx-module 0.10.29) to upstream's newest release, the one that goes with nginx-mod-lua's |
| [lua-resty-http](packages/local/lua-resty-http) | An HTTP client for OpenResty's ngx_http_lua module, on its cosocket API | An update of the [AUR package](https://aur.archlinux.org/packages/lua-resty-http) (0.17.2 of 2024), for nginx-mod-lua, tested with upstream's tests |
| [lua-resty-openssl](packages/local/lua-resty-openssl) | OpenSSL bindings for LuaJIT and OpenResty's ngx_http_lua module, with LuaJIT's FFI | Not on the AUR: for lua-resty-http's client certificates (mTLS), tested with upstream's tests |
| [lua-resty-string](packages/local/lua-resty-string) | String utilities and common hash functions for OpenResty's ngx_http_lua module | An update of the [AUR package](https://aur.archlinux.org/packages/lua-resty-string) (0.16, out of date) to the release OpenResty 1.31.8.1 bundles, for nginx-mod-lua, tested with upstream's tests |
| [luajit-openresty](packages/local/luajit-openresty) | Just-in-time compiler for Lua 5.1: OpenResty's LuaJIT, built as OpenResty builds it | A rework of the [AUR package](https://aur.archlinux.org/packages/luajit-openresty) at the same release, built with OpenResty's Lua 5.2 extensions (`LUAJIT_ENABLE_LUA52COMPAT`), which code for OpenResty relies on, providing `luajit` in Arch Linux's version scheme, and tested with upstream's tests |
| [mago](packages/local/mago) | An extremely fast PHP linter, formatter, and static analyzer, written in Rust. | A fix of the [AUR package](https://aur.archlinux.org/packages/mago), whose tests need more than 50 GB of memory: they are built without fat LTO, until the AUR's does the same |
| [memstrack](packages/local/memstrack) | A memory allocation trace, like a hot spot analyzer for memory allocation | An update of the [AUR package](https://aur.archlinux.org/packages/memstrack), which is out of date at 0.2.2, as a native package that runs with ncurses |
| [nwi-server-kit-git](packages/local/nwi-server-kit-git) | Tools and systemd units of Day of Infamy and Insurgency servers, and Ghidra tools for the Source SDK | Not on the AUR: the server kit of [doi-config](https://github.com/ChrisTX/doi-config), from its `upgrade-project` branch |
| [pcrlock-toolkit-git](packages/local/pcrlock-toolkit-git) | Tools around systemd-pcrlock: declarative component generation, UKI locking, initrd platform security baseline and PCR 15 initrd seal | Not on the AUR: [pcrlock-toolkit](https://github.com/ChrisTX/pcrlock-toolkit)'s package |
| [phppgadmin](packages/local/phppgadmin) | A web-based administration tool for PostgreSQL | An update of the [AUR package](https://aur.archlinux.org/packages/phppgadmin) (7.14.7 of 2023) to upstream's newest release, which supports PHP 8.6 |
| [pkgkiln-git](packages/local/pkgkiln-git) | Registries of PKGBUILDs and local pacman repositories, and the upkeep of AUR packages | The tooling of this repository (pkgkiln, see `docs/design/library.md`) as a package: `pkgkiln` and `pkgkiln-dev`, their man pages and completions, from master on GitHub |
| [pmd](packages/local/pmd) | Extensible cross-language static code analyser | An update of the [AUR package](https://aur.archlinux.org/packages/pmd) (7.12.0, out of date since March 2026), built from source, for the linting of Java code |
| [postsrsd](packages/local/postsrsd) | Provides the Sender Rewriting Scheme (SRS) via TCP-based lookup tables for Postfix | A fix of the [AUR package](https://aur.archlinux.org/packages/postsrsd), whose seccomp sandbox kills the worker processes if they log to syslog, until upstream has it |
| [python-webargs](packages/local/python-webargs) | Declarative parsing and validation of HTTP request objects, with built-in support for popular web frameworks | A fix of the [AUR package](https://aur.archlinux.org/packages/python-webargs), which doesn't build with flit_core 4, for sogo6-server; goes once the AUR's is fixed |
| [sqls](packages/local/sqls) | Language Server Protocol implementation for SQL | An update of the [AUR package](https://aur.archlinux.org/packages/sqls), which is out of date at 0.2.45 |
| [steamworks-sdk](packages/local/steamworks-sdk) | Valve's Steamworks SDK: the headers and libraries of the Steam API, its tools and examples | Built from a copy of the SDK downloaded with a Steamworks login, which Valve gives to its partners under the Steamworks SDK Access Agreement, so not ours to publish; replaces the [AUR package](https://aur.archlinux.org/packages/steamworks-sdk) (1.58) with the latest SDK |
| [termius](packages/local/termius) | Desktop SSH Client | An update of the [AUR package](https://aur.archlinux.org/packages/termius), which is out of date at 9.41.1, to the newest snap, whose files moved to app/ with 10.0 |
| [thelounge](packages/local/thelounge) | Modern self-hosted web IRC client | A fix of the [AUR package](https://aur.archlinux.org/packages/thelounge) at the same release, which crashes with Node.js 26 when its check for updates fails, e.g. after a boot: a backport for its HTTP library got, and units that restart it |
| [tree-sitter-sql](packages/local/tree-sitter-sql) | SQL grammar for tree-sitter | An update of the AUR's [tree-sitter-sql](https://aur.archlinux.org/packages/tree-sitter-sql) and [python-tree-sitter-sql](https://aur.archlinux.org/packages/python-tree-sitter-sql), both orphaned at 0.3.11, as one split package from upstream's release with the generated parser, without npm |

`packages/overrides/` has Arch Linux's packages with changes of ours, as subtrees of Arch's packaging in Arch's style, versioned below Arch's next release (e.g. `12.2-0.1`), which replaces them. `./pkgkiln-dev overrides` says when Arch has caught up and one can go:

| Package | Changes | Until |
| --- | --- | --- |
| [apparmor](packages/overrides/apparmor) | Fixes for the profiles of 5.0, most of them for sockets in mount namespaces, and a pacman hook that loads the profiles again when a package changes them | AppArmor has the fixes ([apparmor#652](https://gitlab.com/apparmor/apparmor/-/issues/652), [apparmor#664](https://gitlab.com/apparmor/apparmor/-/issues/664), [apparmor#727](https://gitlab.com/apparmor/apparmor/-/issues/727), the others not proposed yet), and Arch Linux the hook |
| [devtools](packages/overrides/devtools) | `pkgctl version check` with a single nvchecker run for all packages, and no notice of systemd-nspawn about address families at each start of a container | [devtools!354](https://gitlab.archlinux.org/archlinux/devtools/-/merge_requests/354) and [devtools!357](https://gitlab.archlinux.org/archlinux/devtools/-/merge_requests/357) are released, and Arch Linux has that release |
| [dracut](packages/overrides/dracut) | systemd-pcrextend.socket in the initrd, which systemd 262's systemd-cryptsetup needs; without it, the system doesn't boot | [dracut#2776](https://github.com/dracut-ng/dracut/pull/2776) (merged) is in a release Arch Linux has |
| [fwupd](packages/overrides/fwupd) | Swap files on an encrypted btrfs detected as encrypted, which fwupdmgr security reports as unencrypted | [fwupd#11415](https://github.com/fwupd/fwupd/pull/11415) is released, and Arch Linux has that release |
| [ghidra](packages/overrides/ghidra) | 12.2, and fixes of the no-return analysis that truncates functions in 32-bit GCC binaries | [ghidra#9770](https://github.com/NationalSecurityAgency/ghidra/pull/9770) and [ghidra#10173](https://github.com/NationalSecurityAgency/ghidra/issues/10173) are released, and Arch Linux has 12.2 |
| [strongswan](packages/overrides/strongswan) | More plugins, off by default: TPM 2.0, DNSSEC (unbound), Botan and others; without the old stroke interface (`ipsec.conf`, `ipsec`) | Arch has them ([strongswan!7](https://gitlab.archlinux.org/archlinux/packaging/packages/strongswan/-/merge_requests/7)) |
| [torbrowser-launcher](packages/overrides/torbrowser-launcher) | AppArmor profiles that let Tor Browser 16 run without denials: upstream's changes after 0.3.9, and its command line, thread names and memory pressure on top | A release of torbrowser-launcher has upstream's changes, and ours are upstream as well |
| [valkey](packages/overrides/valkey) | Keeps working after suspend, instead of hanging when it's stopped | [valkey#5203](https://github.com/valkey-io/valkey/pull/5203) in a release |

## Repository layout

- `<package>/`: one AUR package each, added with `git subtree` and published with `./pkgkiln-dev push`, which pushes its `git subtree split` to the AUR. Each one has its own `.editorconfig` and `.pre-commit-config.yaml` (copies of `templates/package`), so its AUR repository can be formatted and checked on its own.
- `packages/local/<package>/` and `packages/overrides/<package>/`: packages built here but never published to the AUR, see [above](#not-on-the-aur). The overrides keep Arch Linux's style, and only the checks that aren't about style run on them.
- `pkgkiln-dev` and `pkgkiln/`: pkgkiln, which manages the packages (Python): `pkgkiln` builds and installs them into an aurutils repository, `pkgkiln-dev` maintains this repository: pulling and pushing them, update checks and upgrades with each `.nvchecker.toml`, the checks and clean-chroot builds of packages with their dependencies from this repository (`pkgkiln build powershell-extra`, also cross-built or under QEMU for `aarch64`, and in Arch Linux 32 for `i686`). It can go on PATH, with completions for bash, zsh, fish and PowerShell (see [CONTRIBUTING.md](CONTRIBUTING.md#pkgkiln-in-your-shell)). See `pkgkiln help` and `./pkgkiln-dev help`.
- `completions/`: the shell completions of `pkgkiln` and `pkgkiln-dev`.
- `systemd/`: the user units of the daily update check, whose tray icon is `pkgkiln-dev tray run` (`./pkgkiln-dev tray install`, see [CONTRIBUTING.md](CONTRIBUTING.md#update-check-in-the-tray)).
- `templates/`: the files shared by all packages.
- `LICENSES/` and `REUSE.toml`: the licences, in the [REUSE](https://reuse.software/) format.

## Contributing

Issues and pull requests are welcome, as are comments on the AUR pages. See [CONTRIBUTING.md](CONTRIBUTING.md) for the setup and the conventions of the packages, and [SECURITY.md](SECURITY.md) for reporting security issues.

## Licence

The packaging files (PKGBUILDs, scripts, configuration) are licensed under the [0BSD](LICENSE) licence, like the packaging of Arch Linux. Patches derived from upstream code keep the upstream licence, as their package's `REUSE.toml` says. The packaged software itself is licensed by its authors, as each PKGBUILD's `license` says.
