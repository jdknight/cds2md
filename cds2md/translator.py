# SPDX-License-Identifier: BSD-2-Clause
# Copyright jdknight

from argparse import Namespace
from bs4 import NavigableString
from bs4 import PageElement
from bs4 import Tag
from cds2md.defs import AdmonitionType
from cds2md.defs import AnchorType
from cds2md.logger import logger
from cds2md.util import escape_markdown
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from urllib.parse import quote
from urllib.parse import unquote
import os
import re
import textwrap


@dataclass
class TranslatorContext:
    anchor_ids: dict
    attachment2target: dict
    jira2summary: dict
    opts: Namespace
    title2target: dict
    userid2name: dict


class Translator:
    def __init__(self, ctx: TranslatorContext, title: str) -> None:
        self.output: list[str] = []

        self.admonition_prefix_context = [False]
        self.admonition_prefix_pending = False
        self.admonition_type = ctx.opts.tweak_admonition_type
        self.anchor_forced = ctx.opts.tweak_anchor_all
        self.anchor_ids = ctx.anchor_ids
        self.anchor_type = ctx.opts.tweak_anchor_type
        self.attachment2target = ctx.attachment2target
        self.html_mode_context = [False]
        self.indent_context: list[str] = []
        self.indent_offset = [0]
        self.jira2summary = ctx.jira2summary
        self.opts = ctx.opts
        self.output_context: list[list[str]] = []
        self.preserve_whitespace = True
        self.table_header_context = [False]
        self.title = title
        self.title2target = ctx.title2target
        self.userid2name = ctx.userid2name
        self.wrap_context = [True]

    def walk(self, node: PageElement) -> None:
        if isinstance(node, Tag):
            try:
                self.dispatch_visit(node)

                for child in node.children:
                    self.walk(child)

                self.dispatch_depart(node)

            # if a node is completed or not applicable, we will ignore it
            except SkipNode:
                pass
        elif isinstance(node, NavigableString):
            self.visit_text(node)

    def dispatch_visit(self, node: Tag) -> None:
        name = self._tag_name(node)
        getattr(self, f'visit_{name}', self.unknown_visit)(node)

    def dispatch_depart(self, node: Tag) -> None:
        name = self._tag_name(node)
        getattr(self, f'depart_{name}', self.unknown_depart)(node)

    def _tag_name(self, node: Tag) -> str:
        # Simplify tag names when trying to map to a method:
        # - Help `ac:link` to be `ac_link`
        # - Handle `[document]` from bs4
        return re.sub(r'[^a-z0-9]', '_', node.name.strip('[]').lower())

    def visit_text(self, node: NavigableString) -> None:
        # ignore empty text entries, except if we are adding a space between
        # tags
        if not node.strip() and node != ' ':
            return

        node_text = str(node)

        # escape text content for markdown
        node_text = escape_markdown(node_text)

        # reduce the wrap if we are indenting any text contents
        wrap = max(self.opts.wrap - self.indent_offset[-1], 0)

        # always disable wrap if context does not support it
        if not self.wrap_context[-1]:
            wrap = 0

        # check if we are configured to wrap content
        if wrap > 0:
            # track any leading/trailing whitespace content, which we want to
            # restore to ensure proper inline spacing between elements
            lead = ' ' if node_text[0].isspace() else ''
            tail = ' ' if node_text[-1].isspace() else ''

            node_text = ' '.join(node_text.split())

            node_text = textwrap.fill(
                node_text,
                break_long_words=False,
                break_on_hyphens=False,
                width=wrap,
            )

            # restore leading whitespace for inlined content; but
            # skip if we are in a context that wants to skip it
            if self.preserve_whitespace:
                node_text = f'{lead}{node_text}'

            # always restore trailing whitespace to ensure there is spacing
            # between this content and any inlined content that may follow;
            # we can cleaning any trailing left over spaces in `newline()`
            node_text += tail

        # check if we should indent this text content
        indent = ' ' * self.indent_offset[-1]
        if indent and node.strip():
            if self.last_ends_with_nl():
                node_text = f'{indent}{node_text}'
            node_text = f'\n{indent}'.join(node_text.splitlines())

        self.append(node_text)

        # ensure re-flag preserving whitespaces after processing text
        self.preserve_whitespace = True

    def visit_a(self, node: Tag) -> None:
        if self.is_html_mode():
            href = node.get('href', '')
            self.append(f'<a href="{href}">')
        else:
            self.append('[')

    def depart_a(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</a>')
        else:
            href = node.get('href', '')
            self.append(f']({href})')

    def visit_ac_image(self, node: Tag) -> None:
        attribs = {
            'alt': cast('str', node.get('ac:alt', '')),
        }

        height = node.get('ac:height')
        if height:
            attribs['height'] = cast('str', height)

        width = node.get('ac:width')
        if width:
            attribs['width'] = cast('str', width)

        attachment_url = node.find('ri:url', recursive=False)
        if attachment_url:
            attribs['src'] = cast('str', attachment_url.get('ri:value', '#'))
            self._build_image(attribs)
            raise SkipNode

        attachment_node = node.find('ri:attachment', recursive=False)
        if not attachment_node:
            logger.warning('unexpected ac:image with no ri:attachment')
            raise SkipNode

        attachment_filename = attachment_node.get('ri:filename')
        if not attachment_filename:
            logger.warning('unexpected ac:image with no attachment filename')
            raise SkipNode

        # check if this attachment is hosted from another page
        attachment_page = attachment_node.find('ri:page', recursive=False)
        if attachment_page:
            page_title = attachment_page.get('ri:content-title', '')
            page_slug = self.title2target.get(page_title)
        else:
            page_slug = self.title2target.get(self.title)

        if not page_slug:
            logger.warning(f'unable to find attachment origin: {self.title}')
            raise SkipNode

        key = (page_slug, attachment_filename)
        attachment_ref = self.attachment2target.get(key)
        if not attachment_ref:
            logger.warning(f'unexpected image with no mapped attachment: {key}')
            raise SkipNode

        attribs['src'] = self._resolve_ref(attachment_ref)
        self._build_image(attribs)
        raise SkipNode

    def _build_image(self, attribs: dict[str, str]) -> None:
        has_size = not self.opts.tweak_image_ignore_size and \
            ('height' in attribs or 'width' in attribs)

        if self.is_html_mode() or self.opts.tweak_html_images or has_size:
            if not attribs['alt']:
                del attribs['alt']
            tag_attribs = ' '.join(f'{k}="{v}"'
                          for k, v in sorted(attribs.items()))
            self.append(f'<img {tag_attribs}>')
        else:
            self.append(f'![{attribs["alt"]}]({attribs["src"]})')

    def visit_ac_inline_comment_marker(self, node: Tag) -> None:
        pass

    def depart_ac_inline_comment_marker(self, node: Tag) -> None:
        pass

    def visit_ac_layout(self, node: Tag) -> None:
        pass

    def depart_ac_layout(self, node: Tag) -> None:
        pass

    def visit_ac_layout_section(self, node: Tag) -> None:
        pass

    def depart_ac_layout_section(self, node: Tag) -> None:
        pass

    def visit_ac_layout_cell(self, node: Tag) -> None:
        pass

    def depart_ac_layout_cell(self, node: Tag) -> None:
        pass

    def visit_ac_link(self, node: Tag) -> None:
        user_tag = node.find('ri:user', recursive=False)
        if user_tag:
            user_key = user_tag.get('ri:userkey')
            if not user_key:
                logger.warning(f'missing user key on ri:user link: {node}')
            elif user_key not in self.userid2name:
                logger.warning(f'missing name map for user key: {user_key}')
            else:
                display_name = self.userid2name.get(user_key)
                self.append(f'@{display_name}')

            raise SkipNode

        if self.is_html_mode():
            href = self._resolve_ac_link_href(node)
            self.append(f'<a href="{href}">')
        else:
            self.append('[')

        # if a page reference and no text description of a link, add the link
        # name now based on the content title value

        content_title_node = node.find(
            [
                'ac:link-body',
                'ac:plain-text-link-body',
            ],
            recursive=False,
        )
        if not content_title_node:
            page_ref_node = node.find('ri:page', recursive=False)
            if page_ref_node:
                target_title = page_ref_node.get('ri:content-title')
                if target_title:
                    self.append(cast('str', target_title))

    def depart_ac_link(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</a>')
        else:
            href = self._resolve_ac_link_href(node)
            self.append(f']({href})')

    def _depart_ac_link_attachment(self, node: Tag) -> str:
        attachment_node = node.find('ri:attachment', recursive=False)
        assert attachment_node

        attachment_filename = attachment_node.get('ri:filename')
        if not attachment_filename:
            logger.warning('unexpected ac:link with no attachment filename')
            raise SkipNode

        # check if this attachment is hosted from another page
        attachment_page = attachment_node.find('ri:page', recursive=False)
        if attachment_page:
            page_title = attachment_page.get('ri:content-title', '')
            page_slug = self.title2target.get(page_title)
        else:
            page_slug = self.title2target.get(self.title)

        if not page_slug:
            logger.warning(f'unable to find attachment origin: {self.title}')
            raise SkipNode

        key = (page_slug, attachment_filename)
        attachment_ref = self.attachment2target.get(key)
        if not attachment_ref:
            logger.warning(f'unexpected link with no mapped attachment: {key}')
            raise SkipNode

        return self._resolve_ref(attachment_ref)

    def _depart_ac_link_anchor(self, node: Tag) -> str:
        base_url = ''

        if node.find('ri:page', recursive=False):
            base_url = self._depart_ac_link_page(node)

        raw_anchor = node.get('ac:anchor', '#')
        return f'{base_url}#{raw_anchor}'

    def _depart_ac_link_page(self, node: Tag) -> str:
        page_ref_node = node.find('ri:page', recursive=False)
        assert page_ref_node
        target_title = page_ref_node.get('ri:content-title')
        page_slug = self.title2target.get(target_title, '#')
        return self._resolve_ref(page_slug)

    def _resolve_ac_link_href(self, node: Tag) -> str:
        if node.get('ac:anchor'):
            href = self._depart_ac_link_anchor(node)
        elif node.find('ri:page', recursive=False):
            href = self._depart_ac_link_page(node)
        elif node.find('ri:attachment', recursive=False):
            href = self._depart_ac_link_attachment(node)
        else:
            href = '#'

        return href

    def visit_ac_link_body(self, node: Tag) -> None:
        pass

    def depart_ac_link_body(self, node: Tag) -> None:
        pass

    def visit_ac_parameter(self, node: Tag) -> None:
        raise SkipNode

    def visit_ac_plain_text_link_body(self, node: Tag) -> None:
        pass

    def depart_ac_plain_text_link_body(self, node: Tag) -> None:
        pass

    def visit_ac_rich_text_body(self, node: Tag) -> None:
        pass

    def depart_ac_rich_text_body(self, node: Tag) -> None:
        pass

    def visit_ac_structured_macro(self, node: Tag) -> None:
        macro_type = node.get('ac:name')
        if not macro_type:
            logger.warning('unexpected structured macro with no name')
            raise SkipNode

        match macro_type:
            case 'anchor':
                self._process_anchor(node)
                raise SkipNode

            case 'chart':
                pass

            case 'code':
                self._add_title_entry(node)

                code_language = ''
                lang_node = node.find('ac:parameter', {'ac:name': 'language'})
                if lang_node:
                    code_language = lang_node.text

                code_data = ''
                code_data_node = node.find('ac:plain-text-body')
                if code_data_node:
                    code_data = code_data_node.text

                if self.is_html_mode():
                    self.append('<pre>')
                else:
                    self.append(f'```{code_language}')
                self.newline()
                self.append(f'{code_data}')
                self.newline()
                if self.is_html_mode():
                    self.append('</pre>')
                else:
                    self.append('```')
                    self.newline(count=2)

                raise SkipNode

            case 'info' | 'note' | 'tip' | 'warning':
                admonition_title = ''
                title_append = ''
                title_node = node.find('ac:parameter', {'ac:name': 'title'})
                if title_node:
                    admonition_title = title_node.text
                    if admonition_title:
                        title_append = f' {admonition_title}'

                match macro_type:
                    case 'info':
                        match self.admonition_type:
                            case AdmonitionType.DOCUSAURUS:
                                self.append(f':::note{title_append}')
                            case AdmonitionType.GITHUB | AdmonitionType.GITLAB:
                                self.append('> [!NOTE]')
                            case AdmonitionType.MYST:
                                self.append('```{note}')
                    case 'note':
                        match self.admonition_type:
                            case AdmonitionType.DOCUSAURUS:
                                self.append(f':::warning{title_append}')
                            case AdmonitionType.GITHUB | AdmonitionType.GITLAB:
                                self.append('> [!WARNING]')
                            case AdmonitionType.MYST:
                                self.append('```{warning}')
                    case 'tip':
                        match self.admonition_type:
                            case AdmonitionType.DOCUSAURUS:
                                self.append(f':::tip{title_append}')
                            case AdmonitionType.GITHUB | AdmonitionType.GITLAB:
                                self.append('> [!TIP]')
                            case AdmonitionType.MYST:
                                self.append('```{tip}')
                    case 'warning':
                        match self.admonition_type:
                            case AdmonitionType.DOCUSAURUS:
                                self.append(f':::caution{title_append}')
                            case AdmonitionType.GITHUB | AdmonitionType.GITLAB:
                                self.append('> [!CAUTION]')
                            case AdmonitionType.MYST:
                                self.append('```{caution}')

                # track if this type of admonition will be prefixed with ">"
                is_admonition_prefixed = False

                match self.admonition_type:
                    case str() if self.admonition_type in {
                        AdmonitionType.DEFAULT,
                        AdmonitionType.GITHUB,
                        AdmonitionType.GITLAB,
                        AdmonitionType.PLAIN,
                    }:
                        is_admonition_prefixed = True

                self.admonition_prefix_context.append(is_admonition_prefixed)

                # with an exception for non-title-leading admonitions, add a
                # newline after registering the admonition entry, which is
                # done after we have configured admonition_prefix_context
                match self.admonition_type:
                    case str() if self.admonition_type not in {
                        AdmonitionType.DEFAULT,
                        AdmonitionType.PLAIN,
                    }:
                        self.newline()

                # include any admonition title (if supported)
                if self.admonition_type != AdmonitionType.DOCUSAURUS:
                    if admonition_title:
                        self.append(f'**{admonition_title}**')
                        self.newline(count=2)

            case 'html':
                html_data = ''
                html_data_node = node.find('ac:plain-text-body')
                if html_data_node:
                    html_data = html_data_node.text

                self.append(f'{html_data}\n\n')
                raise SkipNode

            case 'jira':
                jira_base = self.opts.jira_url

                key_node = node.find('ac:parameter', {'ac:name': 'key'})
                if key_node:
                    jira_key = key_node.text

                    if jira_base:
                        jira_url = f'{jira_base}/browse/{jira_key}'

                        if self.is_html_mode():
                            self.append(f'<a href="{jira_url}">{jira_key}</a>')
                        else:
                            self.append(f'[{jira_key}]({jira_url})')
                    else:
                        self.append(f'{jira_key}')

                    jira_summary = self.jira2summary.get(jira_key)
                    if jira_summary:
                        self.append(f': {jira_summary}')

                jq_node = node.find('ac:parameter', {'ac:name': 'jqlQuery'})
                if jq_node:
                    jq = jq_node.text

                    if jira_base:
                        quoted_jq = quote(jq)
                        jira_url = f'{jira_base}/issues/?jql={quoted_jq}'

                        if self.is_html_mode():
                            self.append(f'<a href="{jira_url}">Jira Query</a>')
                        else:
                            self.append(f'[Jira Query]({jira_url})')
                    else:
                        if self.is_html_mode():
                            self.append('<pre>')
                        else:
                            self.append('```jql')
                        self.newline()
                        self.append(f'{jq}')
                        self.newline()
                        if self.is_html_mode():
                            self.append('</pre>')
                        else:
                            self.append('```')
                        self.newline(count=2)

                raise SkipNode

            case 'math' | 'mathinline':
                raw_text = ''

                body_node = node.find('ac:parameter', {'ac:name': 'body'})
                if body_node:
                    raw_text = body_node.text.strip()

                if not body_node:
                    ptb_node = node.find('ac:plain-text-body', recursive=False)
                    if ptb_node:
                        raw_text = ptb_node.text.strip()

                if raw_text.startswith('--uriencoded--'):
                    raw_text = unquote(raw_text.removeprefix('--uriencoded--'))

                self.append(f'${raw_text.strip()}$')
                raise SkipNode

            case 'noformat':
                noformat_data = ''
                noformat_data_node = node.find(
                    'ac:plain-text-body', recursive=False)
                if noformat_data_node:
                    noformat_data = noformat_data_node.text.strip()

                if self.is_html_mode():
                    self.append('<pre>')
                else:
                    self.append('```')
                self.newline()
                self.append(f'{noformat_data}')
                self.newline()
                if self.is_html_mode():
                    self.append('</pre>')
                else:
                    self.append('```')
                self.newline(count=2)
                raise SkipNode

            case 'panel':
                self._add_title_entry(node)

            case 'plantuml':
                self._add_title_entry(node)

                plantuml_data = ''
                plantuml_data_node = node.find('ac:plain-text-body')
                if plantuml_data_node:
                    plantuml_data = plantuml_data_node.text

                if self.is_html_mode():
                    self.append('<div class="plantuml">')
                else:
                    self.append('```plantuml')
                self.newline()
                self.append(f'{plantuml_data}')
                self.newline()
                if self.is_html_mode():
                    self.append('</div>')
                else:
                    self.append('```')
                self.newline(count=2)
                raise SkipNode

            case 'status':
                self._add_title_entry(node, newlines=False)
                raise SkipNode

            # unsupported macros (no content skip)
            case str() if macro_type in {  # noqa: FURB171
                'expand',
            }:
                logger.debug(f'ignored unsupported macro {macro_type}')

            # unsupported macros (content skip)
            case str() if macro_type in {
                'calendar',
                'children',
                'content-report-table',
                'contributors',
                'create-from-template',
                'create-space-button',
                'details',
                'detailssummary',
                'gallery',
                'livesearch',
                'pagetree',
                'recently-updated',
                'recently-updated-dashboard',
                'roadmap',
                'tasks-report-macro',
                'toc',
                'view-file',
            }:
                self.strip_trailing_whitespaces()
                logger.debug(f'ignored unsupported macro {macro_type}')
                raise SkipNode

            case _:
                if self.opts.development:
                    logger.error(f'unknown confluence macro {macro_type}')
                    logger.error(node)
                    raise SystemExit

                logger.warning(f'unknown confluence macro {macro_type}')
                raise SkipNode

    def depart_ac_structured_macro(self, node: Tag) -> None:
        macro_type = node.get('ac:name')
        assert macro_type

        match macro_type:
            case 'info' | 'note' | 'tip' | 'warning':
                self.output[-1] = self.output[-1].rstrip('\n')

                match self.admonition_type:
                    case AdmonitionType.DOCUSAURUS:
                        self.append(':::')
                        self.newline(count=2)

                    case AdmonitionType.MYST:
                        self.append('```')
                        self.newline(count=2)

                was_admonition_prefixed = self.admonition_prefix_context.pop()
                if was_admonition_prefixed and self.admonition_prefix_pending:
                    self.output.pop()
                    self.newline()

    # legacy macro calls
    visit_ac_macro = visit_ac_structured_macro
    depart_ac_macro = depart_ac_structured_macro

    def visit_ac_task(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<li>')
        else:
            self.append('- ')

    def depart_ac_task(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</li>')
        else:
            self.newline()

    def visit_ac_task_body(self, node: Tag) -> None:
        # we will be capturing all output to bind into a single line
        self.output_context.append(self.output)
        self.output = ['']

    def depart_ac_task_body(self, node: Tag) -> None:
        # group all captured content and restore output capture
        task_contents = ' '.join(''.join(self.output).split())
        self.output = self.output_context.pop()

        self.append(f'{task_contents}')

    def visit_ac_task_id(self, node: Tag) -> None:
        raise SkipNode

    def visit_ac_task_list(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<ul>')

    def depart_ac_task_list(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</ul>')

    def visit_ac_task_status(self, node: Tag) -> None:
        if node.text == 'complete':
            self.output.append('[x] ')
        else:
            self.output.append('[ ] ')

        raise SkipNode

    def depart_ac_task_status(self, node: Tag) -> None:
        pass

    def visit_ac_task_uuid(self, node: Tag) -> None:
        raise SkipNode

    def visit_br(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<br>')
        else:
            self.newline()

        raise SkipNode

    def visit_blockquote(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<blockquote>')
        else:
            self.admonition_prefix_context.append(True)

    def depart_blockquote(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</blockquote>')
        else:
            self.admonition_prefix_context.pop()

            if self.admonition_prefix_pending:
                self.output.pop()
                self.newline()

    def visit_code(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<code>')
        else:
            if node.text:
                self.append(f'`{node.text}`')
            raise SkipNode

    def depart_code(self, node: Tag) -> None:
        assert self.is_html_mode()
        self.append('</code>')

    def visit_colgroup(self, node: Tag) -> None:
        raise SkipNode

    def visit_div(self, node: Tag) -> None:
        pass

    def depart_div(self, node: Tag) -> None:
        self.newline()

    def visit_document(self, node: Tag) -> None:
        pass

    def depart_document(self, node: Tag) -> None:
        pass

    def visit_dd(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<dd>')

    def depart_dd(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</dd>')
        else:
            self.newline(count=2)

    def visit_dl(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<dl>')

    def depart_dl(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</dl>')

    def visit_dt(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<dt>')
        elif not node.find('strong'):
            self.append('**')

    def depart_dt(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</dt>')
        else:
            if not node.find('strong'):
                self.append('**')
            self.newline(count=2)

    def visit_li(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<li>')
        else:
            # if this new li entry did not last end with a newline (e.g. a
            # nested sub-list), add one now
            if not self.last_ends_with_nl():
                self.newline()

            indent = '-' if self.indent_context[-1] == 'ul' else '1.'
            offset = ' ' * self.indent_offset[-2]
            self.append(f'{offset}{indent} ')

            self.preserve_whitespace = False

    def depart_li(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</li>')
        else:
            self.newline()

    def visit_em(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<em>')
        elif node.text.strip():
            self.append('*')

    def depart_em(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</em>')
        elif node.text.strip():
            self.append('*')

    def visit_h1(self, node: Tag) -> None:
        self._visit_header(node)

        if self.is_html_mode():
            self.append('<h1>')
        else:
            self.append('# ')

    def depart_h1(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</h1>')
        else:
            self.newline(count=2)

        self._depart_header(node)

    def visit_h2(self, node: Tag) -> None:
        self._visit_header(node)

        if self.is_html_mode():
            self.append('<h2>')
        else:
            self.append('## ')

    def depart_h2(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</h2>')
        else:
            self.newline(count=2)

        self._depart_header(node)

    def visit_h3(self, node: Tag) -> None:
        self._visit_header(node)

        if self.is_html_mode():
            self.append('<h3>')
        else:
            self.append('### ')

    def depart_h3(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</h3>')
        else:
            self.newline(count=2)

        self._depart_header(node)

    def visit_h4(self, node: Tag) -> None:
        self._visit_header(node)

        if self.is_html_mode():
            self.append('<h4>')
        else:
            self.append('#### ')

    def depart_h4(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</h4>')
        else:
            self.newline(count=2)

        self._depart_header(node)

    def visit_h5(self, node: Tag) -> None:
        self._visit_header(node)

        if self.is_html_mode():
            self.append('<h5>')
        else:
            self.append('##### ')

    def depart_h5(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</h5>')
        else:
            self.newline(count=2)

        self._depart_header(node)

    def visit_h6(self, node: Tag) -> None:
        self._visit_header(node)

        if self.is_html_mode():
            self.append('<h6>')
        else:
            self.append('###### ')

    def depart_h6(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</h6>')
        else:
            self.newline(count=2)

        self._depart_header(node)

    def _visit_header(self, node: Tag) -> None:
        # find all anchors residing in the headers
        for o in node.find_all('ac:structured-macro', {'ac:name': 'anchor'}):
            self._process_anchor(o)
            o.decompose()

        if not self.is_html_mode() and not self.last_ends_with_nl():
            self.newline()

        self.wrap_context.append(False)

    def _depart_header(self, node: Tag) -> None:
        self.wrap_context.pop()

    def visit_hr(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<hr>')
        else:
            self.strip_trailing_whitespaces()
            self.newline(count=2)

            self.append('---')

        self.newline(count=2)
        raise SkipNode

    def visit_img(self, node: Tag) -> None:
        has_size = False

        if not self.opts.tweak_image_ignore_size:
            height = node.get('height')
            if height:
                has_size = True

            width = node.get('width')
            if width:
                has_size = True

        if self.is_html_mode() or self.opts.tweak_html_images or has_size:
            self.append(f'{node}')
        else:
            src = node.get('src', '')
            self.append(f'![]({src})')

        raise SkipNode

    def visit_ol(self, node: Tag) -> None:
        self._visit_list(node)

        if self.is_html_mode():
            self.append('<ol>')
        else:
            self.indent_context.append('ol')
            self.indent_offset.append(self.indent_offset[-1] + 3)

    def depart_ol(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</ol>')
        else:
            self.indent_context.pop()
            self.indent_offset.pop()
            self.newline()

        self._depart_list(node)

    def visit_p(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<p>')

    def depart_p(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</p>')
            self.newline()
        elif self.indent_offset[-1] == 0:
            self.newline(count=2)

    def visit_pre(self, node: Tag) -> None:
        content = node.text.strip()
        if not content:
            raise SkipNode

        if self.is_html_mode():
            self.append(f'{node}')
            raise SkipNode

        self.append('```')
        self.newline()

        # some older confluence output may use br tags to trigger newline hints;
        # if so, we will focus on using br tags as the newline markers over
        # regular newlines
        has_br = node.find('br')
        normalized_content = ''

        # process the content to generate a newline normalized tag data
        for child in node.descendants:
            if isinstance(child, Tag) and child.name == 'br':
                normalized_content += '\n'
            elif isinstance(child, NavigableString):
                for line in child.text.splitlines():
                    normalized_content += line
                    if not has_br:
                        normalized_content += '\n'

        # strip any leading/trailing whitespaces
        normalized_content = normalized_content.strip()

        # take normalizes lines and append/newline inject (to handled nested)
        for line in normalized_content.splitlines():
            self.append(f'{line}')
            self.newline()

        self.strip_trailing_whitespaces()
        self.newline()
        self.append('```')
        self.newline(count=2)
        raise SkipNode

    def visit_ri_attachment(self, node: Tag) -> None:
        raise SkipNode

    def visit_ri_page(self, node: Tag) -> None:
        raise SkipNode

    def visit_s(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<s>')
        elif node.text.strip():
            self.append('~~')

    def depart_s(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</s>')
        elif node.text.strip():
            self.append('~~')

    def visit_span(self, node: Tag) -> None:
        span_class = cast('str', node.get('class', ''))

        # ignore any aui icons
        if 'aui-icon' in span_class:
            raise SkipNode

    def depart_span(self, node: Tag) -> None:
        pass

    def visit_strong(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<strong>')
        elif node.text.strip():
            self.append('**')

    def depart_strong(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</strong>')
        elif node.text.strip():
            self.append('**')

    visit_b = visit_strong
    depart_b = depart_strong

    def visit_sub(self, node: Tag) -> None:
        self.append('<sub>')

    def depart_sub(self, node: Tag) -> None:
        self.append('</sub>')

    def visit_sup(self, node: Tag) -> None:
        self.append('<sup>')

    def depart_sup(self, node: Tag) -> None:
        self.append('</sup>')

    def visit_table(self, node: Tag) -> None:
        # special handling -- single task list
        #
        # Confluence pages may wrap a task list with table. If a table is
        # only containing a task list, we do not need to wrap the list in
        # such a table. Instead, we will jump walking to the task list to
        # process that node set, and skip process any table-related tags.
        if len(node.find_all('tr')) == 1 or len(node.find_all('td')) == 1:
            tr_node = node.find('td')
            assert tr_node
            task_list_node = tr_node.find('ac:task-list')
            if task_list_node:
                self.walk(task_list_node)
                raise SkipNode

        html_mode = self.opts.tweak_html_tables

        # if we are already in an html table, continue this table as an html
        # formatted table
        if self.is_html_mode():
            html_mode = True

        # if we have more than one table header row, force using html format
        thead_node = node.find('thead', recursive=False)
        if thead_node and len(thead_node.find_all('tr')) > 1:
            html_mode = True

        # if we a td element that spans columns or rows, force using html format
        td_span = node.select_one(
            'td[colspan]:not([colspan="1"]), td[rowspan]:not([rowspan="1"])')
        if td_span:
            html_mode = True

        # if we any anchors, force using html format
        if node.find('ac:structured-macro', {'ac:name': 'anchor'}):
            html_mode = True

        # if we any code macros, force using html format
        if node.find('ac:structured-macro', {'ac:name': 'code'}):
            html_mode = True

        # force an html format if:
        if node.find([
                # we have any lists
                'ac:task-list',
                'li',
                # we have a nested table
                'table',
            ]):
            html_mode = True

        self.html_mode_context.append(html_mode)

        if self.is_html_mode():
            self.append('<table>')
            self.newline()

        self.table_header_context.append(False)

    def depart_table(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</table>')

        self.html_mode_context.pop()
        self.newline(count=2)

        self.table_header_context.pop()

    def visit_tbody(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append(' <tbody>')
            self.newline()

    def depart_tbody(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append(' </tbody>')
            self.newline()

    def visit_td(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<td')

            colspan = node.get('colspan', '')
            if colspan:
                self.append(f' colspan="{colspan}"')

            rowspan = node.get('rowspan', '')
            if rowspan:
                self.append(f' rowspan="{rowspan}"')

            self.append('>')
        else:
            self.append('| ')

            # we will be capturing all output to bind into a single line
            self.output_context.append(self.output)
            self.output = ['']

    def depart_td(self, node: Tag) -> None:
        if self.is_html_mode():
            self.strip_trailing_whitespaces()
            self.append('</td>')
        else:
            # group all captured content and restore output capture
            td_contents = ' '.join(''.join(self.output).split())
            self.output = self.output_context.pop()

            self.append(f'{td_contents} ')

    def visit_th(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('<th>')
        else:
            self.append('| ')

            # we will be capturing all output to bind into a single line
            self.output_context.append(self.output)
            self.output = ['']

    def depart_th(self, node: Tag) -> None:
        if self.is_html_mode():
            self.strip_trailing_whitespaces()
            self.append('</th>')
        else:
            # group all captured content and restore output capture
            th_contents = ' '.join(''.join(self.output).split())
            self.output = self.output_context.pop()

            self.append(f'{th_contents} ')

    def visit_thead(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append(' <thead>')
            self.newline()

    def depart_thead(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append(' </thead>')
            self.newline()

    def visit_time(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append(f'{node}')
        else:
            # if a time tag has a promoted time value, use it
            time_display = node.text.strip()

            if time_display:
                self.append(time_display)
                raise SkipNode

            # if not, try to take the explicit datetime value in the time tag
            time_display = cast('str', node.get('datetime', ''))

            if time_display:
                self.append(time_display)

        raise SkipNode

    def visit_tr(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('  <tr>')
        else:
            # if starting a row and this table never had any header entries,
            # build a dummy/empty header
            assert node.parent
            assert node.parent.parent
            thead_node = node.parent.parent.find('thead')
            if not thead_node and not node.find_previous_sibling():
                column_count = len(node.find_all(['td', 'th'], recursive=False))
                if column_count:
                    self.append('| ' * column_count + '|\n')
                    self.append('| - ' * column_count + '|\n')
                    self.table_header_context[-1] = True

    def depart_tr(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</tr>')
            self.newline()
        else:
            # close up the row
            self.append('|\n')

            # generate a line separating from the table's body; while this
            # would typically be done under thead processing, some older
            # Confluence versions may have generated tables with no thead tags
            # and have a leading th in first row and td in others
            if not self.table_header_context[-1]:
                column_count = len(node.find_all(['td', 'th'], recursive=False))
                if column_count:
                    self.append('| - ' * column_count + '|\n')
                    self.table_header_context[-1] = True

    def visit_u(self, node: Tag) -> None:
        self.append('<u>')

    def depart_u(self, node: Tag) -> None:
        self.append('</u>')

    def visit_ul(self, node: Tag) -> None:
        self._visit_list(node)

        if self.is_html_mode():
            self.append('<ul>')
        else:
            self.indent_context.append('ul')
            self.indent_offset.append(self.indent_offset[-1] + 2)

    def depart_ul(self, node: Tag) -> None:
        if self.is_html_mode():
            self.append('</ul>')
        else:
            self.indent_context.pop()
            self.indent_offset.pop()
            self.newline()

        self._depart_list(node)

    def unknown_visit(self, node: Tag) -> None:
        name = self._tag_name(node)
        logger.warning(f'unknown node {name} ({node.name})')

        if self.opts.development:
            logger.error(node)
            raise SystemExit

        raise SkipNode

    def unknown_depart(self, node: Tag) -> None:
        name = self._tag_name(node)

        if self.opts.development:
            logger.error(f'unknown depart {name} ({node.name})')
            logger.error(node)
            raise SystemExit

        logger.debug(f'unknown depart {name} ({node.name})')

    def skip(self) -> None:
        """
        request to skip processing an node

        When translating a given node, this call can raise a skip request to
        indicate that the node can be ignored or has been processed, and the
        translator can be moved to the next node.
        """

        raise SkipNode

    def _visit_list(self, node: Tag) -> None:
        html_mode = self.is_html_mode()

        # if we any code macros, force using html format
        if node.find('ac:structured-macro', {'ac:name': 'code'}):
            html_mode = True

        self.html_mode_context.append(html_mode)

    def _depart_list(self, node: Tag) -> None:
        self.html_mode_context.pop()

    def _add_title_entry(self, node: Tag, *, newlines: bool = True) -> None:
        title_node = node.find('ac:parameter', {'ac:name': 'title'})
        if title_node:
            if self.is_html_mode():
                self.append(f'<strong>{title_node.text}</strong>')
            else:
                self.append(f'**{title_node.text}**')

            if newlines:
                self.newline(count=2)

    def is_html_mode(self) -> bool:
        return self.html_mode_context[-1]

    def _resolve_ref(self, target: str) -> str:
        # determine current page's slug and the target's slug in path form
        page_slug_str = self.title2target.get(self.title)
        assert page_slug_str
        page_slug = Path(page_slug_str)
        target_path = Path(target)

        # determine the relative path between the two; we append a `.ext`
        # extension to help the `relative_to` to always treat the target as a
        # file to allow parent-relative paths to be produced if there was no
        # original extension
        ref = target_path.with_name(f'{target_path.name}.ext')
        # ref = ref.relative_to(page_slug.parent, walk_up=True)  py3.12+
        ref = Path(os.path.relpath(ref, page_slug.parent))     # py3.11
        ref = ref.with_name(ref.name.removesuffix('.ext'))

        logger.debug(f'(ref) {page_slug.as_posix()} -> '
                     f'{target_path.as_posix()} : {ref.as_posix()}')

        final_ref = ref.as_posix()

        # select wiki engines may require a "./" hint for relative references
        # (e.g. GitLab Wiki)
        if self.opts.tweak_reference_relative_hint:
            final_ref = f'./{final_ref}'

        return final_ref

    def _process_anchor(self, node: Tag) -> None:
        anchor_id = None
        parameter_node = node.find('ac:parameter')
        if parameter_node:
            anchor_id = parameter_node.text

        if anchor_id:
            page_slug = self.title2target.get(self.title)
            page_anchors = self.anchor_ids.get(page_slug, set())
            if anchor_id in page_anchors or self.anchor_forced:
                if self.anchor_type == AnchorType.MYST and \
                        not self.is_html_mode():
                    if not self.last_ends_with_nl():
                        self.newline()

                    self.append(f'({anchor_id})=')
                    self.newline()
                else:
                    self.append(f'<span id="{anchor_id}"></span>')
            else:
                logger.debug(f'ignored unused anchor: {anchor_id}')
        else:
            logger.debug('ignored empty anchor')

    def newline(self, count: int = 1) -> None:
        # if starting a newline, ensure our last block does not have any
        # trailing spaces in it
        if self.output:
            self.output[-1] = self.output[-1].rstrip(' ')

        for _ in range(count):
            self.append('\n')

    def append(self, value: str) -> None:
        # If starting a new line for an admonition, we will be populating an
        # "> VALUE" for the entry. If the text being processed now is an empty
        # newline, we only want a ">" marking. However, we want to track that
        # this output is pending another admonition line since if we do not
        # eventually add a new line, we will want to pop/drop the setup ">".
        if self.admonition_prefix_context[-1] and self.last_ends_with_nl():
            self.admonition_prefix_pending = bool(value) and value == '\n'
            if value == '\n':
                self.output.append('>\n')
            else:
                self.output.append(f'> {value}')
        else:
            self.admonition_prefix_pending = False
            self.output.append(value)

    def last_ends_with_nl(self) -> bool:
        return not bool(self.output) or self.output[-1].endswith('\n')

    def strip_trailing_whitespaces(self) -> None:
        while self.output and not self.output[-1].strip():
            self.output.pop()


class SkipNode(Exception):  # noqa: N818
    pass
