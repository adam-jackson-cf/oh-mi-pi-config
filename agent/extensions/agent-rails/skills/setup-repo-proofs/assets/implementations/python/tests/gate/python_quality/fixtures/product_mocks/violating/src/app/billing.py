import mock
from unittest import mock as unittest_mock
import unittest.mock
from pytest_mock import MockerFixture


def receipt(amount: int) -> str:
    return str(amount)
