import unittest

from scripts.check_upstream_stable import (
    compute_next_release_tag,
    parse_stable_tag,
    parse_uapi_version,
    same_sha,
)


class CheckUpstreamStableTests(unittest.TestCase):
    def test_parse_uapi_version_define_and_declare(self):
        self.assertEqual(
            parse_uapi_version("/* Output: KERNEL_SU_UAPI_VERSION */\n#define KERNEL_SU_UAPI_VERSION 7\n"),
            7,
        )
        self.assertEqual(
            parse_uapi_version("#define KERNEL_SU_UAPI_VERSION 0x10\n"),
            16,
        )
        self.assertEqual(
            parse_uapi_version(
                "/* Output: KERNEL_SU_UAPI_VERSION */\n"
                "DECLARE(__u32, KERNEL_SU_UAPI_VERSION, 6);\n"
            ),
            6,
        )
        self.assertEqual(
            parse_uapi_version("/* Output: KERNEL_SU_UAPI_VERSION */\n__u32 uapi_version;\n"),
            0,
        )

    def test_same_sha_handles_short_and_full_hashes(self):
        full = "4bec532dd447e2852aa8932afa768255350c103a"
        self.assertTrue(same_sha(full, full))
        self.assertTrue(same_sha(full[:8], full))
        self.assertTrue(same_sha(full, full[:8].upper()))
        self.assertFalse(same_sha(full[:6], full))
        self.assertFalse(same_sha("", full))
        self.assertFalse(same_sha("c776d8ab", full))

    def test_parse_stable_tag_filters_non_stable(self):
        self.assertEqual(parse_stable_tag("v3.0.0"), (3, 0, 0, 0))
        self.assertEqual(parse_stable_tag("v3.1.2-r1"), (3, 1, 2, 1))
        self.assertIsNone(parse_stable_tag("manager-ci"))
        self.assertIsNone(parse_stable_tag("v3.1.0-rc1"))
        self.assertIsNone(parse_stable_tag("v3.1.0-alpha1"))

    def test_compute_next_release_tag(self):
        self.assertEqual(compute_next_release_tag("v1.5", {"v1.5", "v1.6"}, None), "v1.7")
        self.assertEqual(compute_next_release_tag("v1.5", {"v1.5"}, "v2.0"), "v2.0")


if __name__ == "__main__":
    unittest.main()
