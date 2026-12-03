# SPDX-License-Identifier: BSD-2-Clause
# Copyright jdknight

from tests import DATA_FOLDER
from tests import Cds2mdTranslatorTestCase


class TestTranslatorImg(Cds2mdTranslatorTestCase):
    def test_translator_img_basic_html(self) -> None:
        file = DATA_FOLDER / 'img.storage'
        data = file.read_text()

        opts = self.build_opts()
        opts.tweak_html_images = True

        body = self.translate(data, opts=opts)

        expected = '<img src="pic.png"/>'

        self.assertEqual(expected, body)

    def test_translator_img_basic_markdown(self) -> None:
        file = DATA_FOLDER / 'img.storage'
        data = file.read_text()

        body = self.translate(data)

        expected = '![](pic.png)'

        self.assertEqual(expected, body)

    def test_translator_img_sized_html_explicit(self) -> None:
        file = DATA_FOLDER / 'img-sized.storage'
        data = file.read_text()

        opts = self.build_opts()
        opts.tweak_html_images = True

        body = self.translate(data, opts=opts)

        expected = '<img height="100" src="pic2.png" width="200"/>'

        self.assertEqual(expected, body)

    def test_translator_img_sized_html_implicit(self) -> None:
        file = DATA_FOLDER / 'img-sized.storage'
        data = file.read_text()

        body = self.translate(data)

        expected = '<img height="100" src="pic2.png" width="200"/>'

        self.assertEqual(expected, body)

    def test_translator_img_markdown_ignore_size(self) -> None:
        file = DATA_FOLDER / 'img-sized.storage'
        data = file.read_text()

        opts = self.build_opts()
        opts.tweak_image_ignore_size = True

        body = self.translate(data, opts=opts)

        expected = '![](pic2.png)'

        self.assertEqual(expected, body)

