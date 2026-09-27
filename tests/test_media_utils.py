import unittest

from media_utils import infer_extension


class InferExtensionTest(unittest.TestCase):
    def test_uses_file_name_suffix_first(self):
        self.assertEqual(
            infer_extension(file_name="clip.MKV", mime_type="video/mp4"),
            "mkv",
        )

    def test_falls_back_to_mime_type(self):
        self.assertEqual(
            infer_extension(file_name=None, mime_type="video/mp4"),
            "mp4",
        )
        self.assertEqual(infer_extension(mime_type="image/jpeg"), "jpg")
        self.assertEqual(infer_extension(mime_type="audio/mp4"), "m4a")

    def test_falls_back_to_attribute_kinds(self):
        self.assertEqual(infer_extension(attribute_kinds=["video"]), "mp4")
        self.assertEqual(infer_extension(attribute_kinds=["audio"]), "mp3")
        self.assertEqual(infer_extension(attribute_kinds=["voice"]), "ogg")
        self.assertEqual(infer_extension(attribute_kinds=["sticker"]), "webp")
        self.assertEqual(infer_extension(attribute_kinds=["animated"]), "mp4")

    def test_photo_defaults_to_jpg(self):
        self.assertEqual(infer_extension(is_photo=True), "jpg")

    def test_unknown_defaults_to_bin(self):
        self.assertEqual(infer_extension(), "bin")

    def test_file_name_without_dot_is_ignored(self):
        self.assertEqual(infer_extension(file_name="noextension"), "bin")


if __name__ == "__main__":
    unittest.main()
