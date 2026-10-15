"""Blockly 生成代码在 exec(env) 单命名空间下的回归（含质数矩阵）。"""
import math
import sys
import unittest
from io import StringIO
from numbers import Number
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))


def _blockly_math_is_prime(n):
    """与 blockly/python_compressed.js math_isPrime 逻辑一致。"""
    if not isinstance(n, Number):
        try:
            n = float(n)
        except Exception:
            return False
    if n == 2 or n == 3:
        return True
    if n <= 1 or n % 1 != 0 or n % 2 == 0 or n % 3 == 0:
        return False
    for x in range(6, int(math.sqrt(n)) + 2, 6):
        if n % (x - 1) == 0 or n % (x + 1) == 0:
            return False
    return True


BLOCKLY_MATH_IS_PRIME_CODE = '''
import math
from numbers import Number

def math_isPrime(n):
  if not isinstance(n, Number):
    try:
      n = float(n)
    except:
      return False
  if n == 2 or n == 3:
    return True
  if n <= 1 or n % 1 != 0 or n % 2 == 0 or n % 3 == 0:
    return False
  for x in range(6, int(math.sqrt(n)) + 2, 6):
    if n % (x - 1) == 0 or n % (x + 1) == 0:
      return False
  return True
'''


PRIME_MATRIX = [
    (1, False),
    (2, True),
    (3, True),
    (4, False),
    (5, True),
    (6, False),
    (9, False),
    (11, True),
    (15, False),
    (17, True),
    (25, False),
    (97, True),
    (100, False),
    (121, False),
    (997, True),
]


class PythonExecNamespaceTests(unittest.TestCase):
    def _make_env(self):
        buf = StringIO()

        def custom_print(*args, **kwargs):
            sep = kwargs.get("sep", " ")
            end = kwargs.get("end", "\n")
            buf.write(sep.join(map(str, args)) + end)

        return {"__builtins__": __builtins__, "print": custom_print}, buf

    def test_exec_single_namespace_import_visible_in_function(self):
        env, buf = self._make_env()
        code = (
            BLOCKLY_MATH_IS_PRIME_CODE
            + "\nif math_isPrime(5):\n  print('ok')\n"
        )
        exec(code, env)
        self.assertEqual(buf.getvalue(), "ok\n")
        self.assertIn("Number", env)
        self.assertTrue(env["math_isPrime"](5))

    def test_exec_dual_namespace_reproduces_name_error(self):
        env, _buf = self._make_env()
        locals_dict = {}
        code = (
            BLOCKLY_MATH_IS_PRIME_CODE
            + "\nprint(math_isPrime(5))\n"
        )
        with self.assertRaises(NameError):
            exec(code, env, locals_dict)

    def test_math_is_prime_reference_matrix(self):
        for n, expected in PRIME_MATRIX:
            with self.subTest(n=n, expected=expected):
                self.assertEqual(_blockly_math_is_prime(n), expected)

    def test_math_is_prime_via_exec_for_matrix(self):
        env, _buf = self._make_env()
        exec(BLOCKLY_MATH_IS_PRIME_CODE, env)
        fn = env["math_isPrime"]
        for n, expected in PRIME_MATRIX:
            with self.subTest(n=n, expected=expected):
                self.assertEqual(fn(n), expected)


if __name__ == "__main__":
    unittest.main()
