# CDS2MD

[![pip Version](https://badgen.net/pypi/v/cds2md?label=PyPI)](https://pypi.python.org/pypi/cds2md)
[![Build Status](https://github.com/jdknight/cds2md/actions/workflows/build.yml/badge.svg)](https://github.com/jdknight/cds2md/actions/workflows/build.yml)

## Overview

This utility can be used to convert Confluence® Data Center pages to Markdown.
Atlassian's Confluence Data Center is [scheduled for end-of-life in 2029][eol].
This tool can be used in an attempt migrate data from Confluence Data Center
instances to another location.

## Requirements

* [Python][python] 3.11+

## Installation

This tool can be installed using [pip][pip] or [pipx][pipx]:

```shell
pipx install cds2md
 (or)
pip install -U cds2md
 (or)
python -m pip install -U cds2md
```

# Usage

This tool can be invoked from a command line using:

```none
cds2md --help
 (or)
python -m cds2md --help
```

A minimal example run is as follows:

```
export CDS2MD_CONFLUENCE_TOKEN=TOKEN
export CDS2MD_CONFLUENCE_SPACE_KEY=MYSPACE
export CDS2MD_CONFLUENCE_URL=https://wiki.example.com/
cds2md
```

This will fetch page information from a Confluence space and store this data
into a local cache folder (`.cds2md-cache/`). Once all pages are fetched,
content will be converted to Markdown and placed in the output directory
(`output/`).

# Options

The following is a list of available options:

```
positional arguments:
  {all,connection-check,fetch,process}
                        action to perform (default: all)

options:
  -h, --help            show this help message and exit
  --ca-certificate CA_CERTIFICATE
                        ca certificate to use when communicating with Confluence
  --cache CACHE         path to store fetch cached data
  --conf, -C CONF       configuration file to load
  --confluence-space-key CONFLUENCE_SPACE_KEY
                        space to query for pages
  --confluence-token CONFLUENCE_TOKEN
                        token used to query the Confluence instance
  --confluence-token-file CONFLUENCE_TOKEN_FILE
                        file which holds a Confluence token to use
  --confluence-token-stdin
                        pass in the token via the standard input stream
  --confluence-url CONFLUENCE_URL
                        url of the Confluence data center instance to interact with
  --cql-mode            search for pages with cql api over content api
  --debug               enabling debugging logs
  --development         configure to operate in a development state
  --enable-jira-api-features
                        enable features that query jira api for content
  --flat                ignore any Confluence-detected hierarchy structure
  --header, -H HEADER   http headers to include in requests
  --ignore-cache        ignore any cached content
  --ignore-tls          ignore all TLS checks when communicating with Confluence
  --jira-url JIRA_URL   base url to use for any jira links
  --output OUTPUT       path to output markdown content into
  --sphinx-toctree      enable sphinx toctree generation
  --timeout TIMEOUT     timeout for connection REST requests to Confluence
  --tweak-admonition-type {default,docusaurus,github,gitlab,myst,plain}
                        admonition formatting to use
  --tweak-anchor-all    force add all anchor entries
  --tweak-anchor-type {default,html,myst}
                        anchor formatting to use
  --tweak-html-images   force all images to be generated as html-based images
  --tweak-html-tables   force all tables to be generated as html-based tables
  --tweak-image-ignore-size
                        ignore image sizes for consideration to change markdown
  --tweak-reference-extensionless
                        avoid adding the .md extension in references
  --tweak-reference-relative-hint
                        explicitly add a ./ prefix for relative references
  --tweak-title-type {default,gitlab}
                        page title type to use
  --version             show program's version number and exit
  --wrap WRAP           hint to the number of characters to wrap to
```

# Translator Overrides

Users can perform custom translator overrides by defining a `conf.py` file and
register a custom translator inside a `cds2md_setup` call. For example:

```python
from cds2md.translator import Translator

class CustomTranslator(Translator):
    def visit_ac_structured_macro(self, node) -> None:
        macro_type = node.get('ac:name')

        match macro_type:
            case 'custom':
                content = ''
                content_node = node.find('content')
                if content_node:
                    content = content_node.text

                if content:
                    self.append('```')
                    self.newline()
                    self.append(f'{content}')
                    self.newline()
                    self.append('```')
                    self.newline(count=2)

                self.skip()

            case _:
                super().visit_ac_structured_macro(node)

def cds2md_setup(app):
    app.set_translator(CustomTranslator)
```

----

The CDS2MD project is unaffiliated with Atlassian.\
Atlassian is a registered trademark of Atlassian Pty Ltd.\
Confluence is a registered trademark of Atlassian Pty Ltd.


[eol]: https://www.atlassian.com/licensing/data-center-end-of-life
[pip]: https://pip.pypa.io/
[pipx]: https://pipx.pypa.io/
[python]: https://www.python.org/
