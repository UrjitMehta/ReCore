
"""
virtualbox_manager.py

Windows-host controller for VirtualBox VM CPU configuration.

Responsibilities:
    - Execute VBoxManage commands.
    - Inspect VM state and CPU configuration.
    - Configure maximum vCPUs and CPU hot-plugging.
    - Hot-add and hot-remove vCPUs on running VMs.

CPU 0 must remain online.
"""

import logging
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Iterable


class VirtualBoxError(RuntimeError):
    """Raised when a VirtualBox operation fails."""


class VirtualBoxManager:
    """Manage VirtualBox VM CPU configuration from the host."""

    # Pause after each hot-plug operation. Guests that receive several CPUs
    # at once can leave some attached but offline.
    cpu_change_delay = 1.0

    def __init__(self, vboxmanage_path: str | None = None):
        if vboxmanage_path is None:
            vboxmanage_path = (
                r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe"
            )

        self.vboxmanage_path = Path(vboxmanage_path)

        if not self.vboxmanage_path.exists():
            raise FileNotFoundError(
                f"VBoxManage not found: {self.vboxmanage_path}"
            )

    def _run(self, *args: str) -> str:
        """Execute VBoxManage and return its output."""

        command = [str(self.vboxmanage_path), *args]

        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

        if result.returncode != 0:
            raise VirtualBoxError(
                f"VBoxManage command failed:\n"
                f"{' '.join(command)}\n"
                f"{result.stderr.strip()}"
            )

        return result.stdout.strip()

    def list_vms(self) -> list[dict[str, str]]:
        """List registered VirtualBox VMs."""

        output = self._run("list", "vms")
        vms = []

        for line in output.splitlines():
            if not line.strip():
                continue

            _, separator, remainder = line.partition('"')

            if not separator:
                continue

            vm_name, _, uuid_part = remainder.partition('"')

            vms.append({
                "name": vm_name,
                "uuid": uuid_part.strip().strip("{}"),
            })

        return vms

    
    def get_vm_info(self, vm_name: str) -> dict[str, Any]:
        """Read VM state, maximum vCPUs and CPU hot-plug setting."""

        machine_output = self._run(
            "showvminfo",
            vm_name,
            "--machinereadable",
        )

        info = {}

        for line in machine_output.splitlines():
            key, separator, value = line.partition("=")

            if separator:
                info[key.strip()] = value.strip().strip('"')

        # Read the authoritative CPU configuration from the VM XML.
        cfg_file = info.get("CfgFile")

        if not cfg_file:
            raise VirtualBoxError(
                f"VirtualBox did not report the configuration file for {vm_name}."
            )

        import xml.etree.ElementTree as ET

        try:
            root = ET.parse(cfg_file).getroot()
        except (OSError, ET.ParseError) as exc:
            raise VirtualBoxError(
                f"Could not read CPU configuration for {vm_name}: {exc}"
            ) from exc

        cpu_element = next(
            (
                element
                for element in root.iter()
                if element.tag.rsplit("}", 1)[-1] == "CPU"
            ),
            None,
        )
        if cpu_element is None:
            raise VirtualBoxError(
                f"CPU configuration not found for {vm_name}."
            )

        hotplug_value = cpu_element.get("hotplug")

        if hotplug_value is None:
            cpu_hotplug = "off"
        elif hotplug_value.lower() == "true":
            cpu_hotplug = "on"
        elif hotplug_value.lower() == "false":
            cpu_hotplug = "off"
        else:
            raise VirtualBoxError(
                f"Unrecognized CPU hot-plug setting for {vm_name}: "
                f"{hotplug_value}"
            )

        return {
            "name": vm_name,
            "state": info.get("VMState"),
            "max_vcpus": (
                int(cpu_element.get("count"))
                if cpu_element.get("count")
                else None
            ),
            "cpu_hotplug": cpu_hotplug,
            "raw": info,
        }


    def configure_vm(
        self,
        vm_name: str,
        max_vcpus: int = 8,
    ) -> None:
        """
        Configure maximum vCPUs and enable CPU hot-plugging.

        The VM must be powered off.
        """

        if (
            not isinstance(max_vcpus, int)
            or isinstance(max_vcpus, bool)
            or max_vcpus < 1
        ):
            raise ValueError(
                "max_vcpus must be a positive integer"
            )

        info = self.get_vm_info(vm_name)

        if info["state"] != "poweroff":
            raise VirtualBoxError(
                f"{vm_name} must be powered off before "
                "changing its maximum vCPU configuration."
            )

        self._run(
            "modifyvm",
            vm_name,
            "--cpus",
            str(max_vcpus),
            "--cpu-hotplug",
            "on",
        )

    def plug_cpu(
        self,
        vm_name: str,
        cpu_id: int,
        online_cpu_ids: Iterable[int],
    ) -> str:
        """Hot-add one CPU to a running VM."""

        self._validate_cpu_id(cpu_id)

        online = set(online_cpu_ids)
        info = self.get_vm_info(vm_name)

        self._validate_runtime_hotplug(info, vm_name)

        if cpu_id in online:
            raise VirtualBoxError(
                f"CPU {cpu_id} is already online in {vm_name}."
            )

        if info["max_vcpus"] is not None and cpu_id >= info["max_vcpus"]:
            raise VirtualBoxError(
                f"CPU {cpu_id} exceeds {vm_name}'s maximum "
                f"of {info['max_vcpus']} vCPUs."
            )

        return self._run(
            "controlvm",
            vm_name,
            "plugcpu",
            str(cpu_id),
        )

    def unplug_cpu(
        self,
        vm_name: str,
        cpu_id: int,
        online_cpu_ids: Iterable[int],
    ) -> str:
        """Hot-remove one CPU from a running VM."""

        self._validate_cpu_id(cpu_id)

        online = set(online_cpu_ids)
        info = self.get_vm_info(vm_name)

        self._validate_runtime_hotplug(info, vm_name)

        if cpu_id not in online:
            raise VirtualBoxError(
                f"CPU {cpu_id} is not online in {vm_name}."
            )

        if len(online) <= 1:
            raise VirtualBoxError(
                f"Cannot remove the last online CPU from {vm_name}."
            )

        return self._run(
            "controlvm",
            vm_name,
            "unplugcpu",
            str(cpu_id),
        )


    def set_online_vcpus(self, vm_name: str, target_count: int, online_cpu_ids: Iterable[int]) -> list[int]:
        """
        Reconcile the VM's online vCPU count with its target.

        CPU 0 is always retained. Additional CPUs are plugged
        or unplugged using VirtualBox runtime controls.
        """

        if (
            not isinstance(target_count, int)
            or isinstance(target_count, bool)
            or target_count < 1
        ):
            raise ValueError("target_count must be a positive integer")

        info = self.get_vm_info(vm_name)

        self._validate_runtime_hotplug(info, vm_name)

        max_vcpus = info["max_vcpus"]

        if max_vcpus is None or target_count > max_vcpus:
            raise VirtualBoxError(
                f"Target of {target_count} vCPUs exceeds "
                f"{vm_name}'s maximum of {max_vcpus}."
            )

        online = set(online_cpu_ids)

        if not online or 0 not in online:
            raise VirtualBoxError(
                f"Invalid online CPU report for {vm_name}: {sorted(online)}"
            )

        if any(
            not isinstance(cpu_id, int)
            or isinstance(cpu_id, bool)
            or cpu_id < 0
            or cpu_id >= max_vcpus
            for cpu_id in online
        ):
            raise VirtualBoxError(
                f"Invalid CPU IDs reported by {vm_name}: {sorted(online)}"
            )

        # Remove excess CPUs, starting with the highest CPU ID.
        # A CPU the guest will not release is skipped, not fatal.
        for cpu_id in sorted(online - {0}, reverse=True):
            if len(online) <= target_count:
                break

            try:
                self.unplug_cpu(vm_name, cpu_id, online)
            except VirtualBoxError as exc:
                logging.warning("Could not remove CPU %s from %s: %s", cpu_id, vm_name, exc)
            else:
                online.remove(cpu_id)

            time.sleep(self.cpu_change_delay)

        # Add missing CPUs, starting with the lowest offline ID.
        for cpu_id in sorted(set(range(max_vcpus)) - online):
            if len(online) >= target_count:
                break

            try:
                self.plug_cpu(vm_name, cpu_id, online)
            except VirtualBoxError as exc:
                if "already attached" not in str(exc):
                    raise

                # VirtualBox has the CPU but the guest is not using it:
                # detach and add it again. If that fails, use another CPU.
                logging.warning("Re-adding stale CPU %s of %s", cpu_id, vm_name)

                try:
                    self.unplug_cpu(vm_name, cpu_id, online | {cpu_id})
                    time.sleep(self.cpu_change_delay)
                    self.plug_cpu(vm_name, cpu_id, online)
                except VirtualBoxError as retry_exc:
                    logging.warning("Could not re-add CPU %s of %s: %s", cpu_id, vm_name, retry_exc)
                    continue

            online.add(cpu_id)
            time.sleep(self.cpu_change_delay)

        if len(online) < target_count:
            raise VirtualBoxError(
                f"Could only bring {len(online)} of {target_count} CPUs online in {vm_name}."
            )

        return sorted(online)


    @staticmethod
    def _validate_runtime_hotplug(
        info: dict[str, Any],
        vm_name: str,
    ) -> None:
        """Validate VM state and hot-plug configuration."""

        if info["state"] != "running":
            raise VirtualBoxError(
                f"{vm_name} must be running for runtime CPU changes."
            )

        if info["cpu_hotplug"] != "on":
            raise VirtualBoxError(
                f"CPU hot-plugging is not confirmed as enabled "
                f"for {vm_name}."
            )

    @staticmethod
    def _validate_cpu_id(cpu_id: int) -> None:
        """Validate a hot-plug CPU identifier."""

        if not isinstance(cpu_id, int) or isinstance(cpu_id, bool):
            raise TypeError("cpu_id must be an integer")

        if cpu_id <= 0:
            raise ValueError(
                "CPU 0 cannot be unplugged or hot-plugged."
            )
