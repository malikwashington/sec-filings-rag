"""AN1: enum and const compare JSON values, so booleans never equal numbers."""

import unittest

from filingqa import anthropic_client


class BoolEnumTests(unittest.TestCase):
    def matches(self, value, schema):
        return anthropic_client._matches_shape(value, schema)

    def test_number_is_not_a_boolean_in_enum(self):
        self.assertFalse(self.matches(1, {"enum": [True, False]}))
        self.assertFalse(self.matches(0, {"enum": [True, False]}))

    def test_boolean_is_not_a_number_in_const(self):
        self.assertFalse(self.matches(True, {"const": 1}))
        self.assertFalse(self.matches(False, {"const": 0}))

    def test_boolean_is_not_a_number_in_enum(self):
        self.assertFalse(self.matches(True, {"enum": [1]}))

    def test_same_kinds_still_match(self):
        self.assertTrue(self.matches(True, {"enum": [True]}))
        self.assertTrue(self.matches(1, {"enum": [1]}))
        self.assertTrue(self.matches(False, {"const": False}))

    def test_integer_and_float_of_equal_value_match(self):
        self.assertTrue(self.matches(1, {"const": 1.0}))
        self.assertTrue(self.matches(1.0, {"enum": [1]}))

    def test_nested_values_compare_the_same_way(self):
        self.assertFalse(self.matches([1], {"enum": [[True]]}))
        self.assertFalse(self.matches({"a": 0}, {"const": {"a": False}}))
        self.assertTrue(self.matches({"a": [True, 2]}, {"const": {"a": [True, 2.0]}}))
        self.assertFalse(self.matches([1, 2], {"const": [1]}))
        self.assertFalse(self.matches({"a": 1}, {"const": {"a": 1, "b": 2}}))


if __name__ == "__main__":
    unittest.main()
