#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from mas.lab.benchmark.schedule.run_batch.load import _view_dataset_items

ITEMS = [{"id": "a", "kind": "x"}, {"id": "b", "kind": "x"}, {"id": "c", "kind": "y"}]


def test_a_value_matches_one_item() -> None:
    assert [i["id"] for i in _view_dataset_items(ITEMS, dataset_filter={"id": "b"})] == ["b"]


def test_a_list_matches_any_of_its_values() -> None:
    assert [i["id"] for i in _view_dataset_items(ITEMS, dataset_filter={"id": ["a", "c"]})] == ["a", "c"]
    assert [i["id"] for i in _view_dataset_items(ITEMS, dataset_filter={"id": ["a", "c"], "kind": "y"})] == ["c"]
