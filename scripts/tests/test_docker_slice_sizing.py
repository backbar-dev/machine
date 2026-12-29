#!/usr/bin/env python3
"""The docker role's memory-tier ceilings follow the host's memory, and a 2 GB
host (1967 MiB) or larger renders exactly the figures that were
fixed before. Run: python3 scripts/tests/test_docker_slice_sizing.py"""

import os
import unittest

import jinja2
import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ROLE = os.path.join(ROOT, "ansible", "roles", "docker")
NAMES = ["docker_slice_memory_max", "docker_slice_swap_max", "docker_noswap_memory_max",
         "docker_batch_memory_max", "docker_data_memory_max"]
# What the role set before the sizing was derived, for a 1967 MiB host.
FIXED = {"docker_slice_memory_max": "1600M", "docker_slice_swap_max": "1024M",
         "docker_noswap_memory_max": "1100M", "docker_batch_memory_max": "700M",
         "docker_data_memory_max": "900M"}


def resolve(memtotal_mb, overrides=None):
    with open(os.path.join(ROLE, "defaults", "main.yml"), encoding="utf-8") as fh:
        variables = yaml.safe_load(fh)
    variables.update(overrides or {})
    variables["ansible_facts"] = {"memtotal_mb": memtotal_mb}
    env = jinja2.Environment()
    # Ansible resolves a variable only when it is used; settle them by passes,
    # each rendering the templated ones from the values the last pass left.
    for _ in range(10):
        for k, v in list(variables.items()):
            if isinstance(v, str) and "{{" in v:
                try:
                    variables[k] = env.from_string(v).render(**variables).strip()
                except jinja2.UndefinedError:
                    pass
    return {n: variables[n] for n in NAMES}


def render_slice(name, values):
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["unit_value"] = str  # test_written_values.py tests the filter
    with open(os.path.join(ROLE, "templates", name), encoding="utf-8") as fh:
        return env.from_string(fh.read()).render(**values, docker_front_cpu_weight=400, docker_batch_cpu_weight=50)


class Sizing(unittest.TestCase):
    def test_2gb_host_is_unchanged(self):
        self.assertEqual(resolve(1967), FIXED)

    def test_larger_hosts_are_unchanged(self):
        for mb in (1800, 1900, 3900, 7900, 16000):
            self.assertEqual(resolve(mb), FIXED, mb)

    def test_512mb_host_is_scaled(self):
        got = resolve(452)
        self.assertEqual(got, {"docker_slice_memory_max": "368M", "docker_slice_swap_max": "235M",
                               "docker_noswap_memory_max": "253M", "docker_batch_memory_max": "161M",
                               "docker_data_memory_max": "207M"})

    def test_ceilings_keep_their_order(self):
        for mb in (256, 452, 960, 1400, 1799):
            g = {k: int(v[:-1]) for k, v in resolve(mb).items()}
            self.assertLess(g["docker_noswap_memory_max"], g["docker_slice_memory_max"], mb)
            self.assertLess(g["docker_slice_memory_max"], mb, mb)

    def test_explicit_value_wins(self):
        self.assertEqual(resolve(452, {"docker_slice_memory_max": "300M"})["docker_slice_memory_max"], "300M")

    def test_templates_render_the_figures(self):
        v = resolve(1967)
        self.assertIn("MemoryMax=1600M", render_slice("vps.slice.j2", v))
        self.assertIn("MemorySwapMax=1024M", render_slice("vps.slice.j2", v))
        self.assertIn("MemoryMax=1100M", render_slice("vps-noswap.slice.j2", v))
        self.assertIn("MemoryMax=700M", render_slice("vps-batch.slice.j2", v))
        self.assertIn("MemoryMax=900M", render_slice("vps-data.slice.j2", v))


if __name__ == "__main__":
    unittest.main()
