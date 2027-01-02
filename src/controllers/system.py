# coding: utf-8

"""System information (OS, kernel, hardware, network) and system actions."""

# Import libraries
import os
import subprocess
import platform
import socket
from typing import Optional
import distro
import psutil
from src.controllers.linupdate_exception import LinupdateException

class System:
    """System information and actions."""
    def is_root(self) -> bool:
        """Return true if current user is root or sudo"""
        if os.geteuid() == 0:
            return True

        return False


    def check(self) -> None:
        """Check if the program is running on a supported Linux distribution"""
        # Check if the program is running on Linux
        if platform.system() != 'Linux':
            raise LinupdateException('This program only works on Linux')

        # Check if the program is running on a supported Linux distribution (will raise an exception if not supported)
        self.get_os_family()


    def get_os_family(self) -> str:
        """Return the OS family"""
        if (distro.name() in ['Debian GNU/Linux', 'Debian', 'Ubuntu', 'Kubuntu', 'Xubuntu', 'Linux Mint']):
            return 'Debian'

        if (distro.name() in ['Red Hat Enterprise Linux', 'CentOS Linux', 'CentOS Stream', 'Fedora', 'Fedora Linux', 'AlmaLinux', 'Alma Linux', 'RockyLinux', 'Rocky Linux', 'Oracle Linux Server']):
            return 'Redhat'

        raise LinupdateException('This program does not support your Linux distribution "' + distro.name() + '" yet.')


    @staticmethod
    def get_distribution() -> distro.LinuxDistribution:
        """Return the distribution as it is now: the functions of the distro module keep what they have read first, the agent would send
        the previous version until its restart when the host is upgraded"""
        return distro.LinuxDistribution()


    def get_os_name(self) -> str:
        """Return the OS name"""
        return self.get_distribution().name()


    def get_os_version(self) -> str:
        """Return the OS version"""
        return self.get_distribution().version()


    def get_os_release(self) -> dict:
        """Return the fields of /etc/os-release identifying the distribution and its release, only those set

        e.g. {'id': 'linuxmint', 'id_like': 'ubuntu debian', 'version_id': '22', 'version_codename': 'wilma', 'ubuntu_codename': 'noble'}
        The reposerver uses them to match the packages with the vulnerability databases of the distribution (or of its parent)
        """
        fields = ['id', 'id_like', 'version_id', 'version_codename', 'ubuntu_codename', 'debian_codename']
        os_release = self.get_distribution().os_release_info()

        return {field: os_release[field] for field in fields if os_release.get(field)}


    def get_kernel(self) -> str:
        """Return the kernel version"""
        return platform.release()


    def get_arch(self) -> str:
        """Return the architecture"""
        return platform.machine()


    def get_virtualization(self) -> str:
        """Return the virtualization type"""
        # virt-what is a package dependency but may have been removed
        if not os.path.isfile('/usr/sbin/virt-what'):
            return 'Unknown'

        # Detect virtualization type (virt-what prints one fact per line, nothing on bare-metal)
        result = subprocess.run(
            ['/usr/sbin/virt-what'],
            stdout = subprocess.PIPE,
            stderr = subprocess.PIPE,
            universal_newlines = True,
            check = False
        )

        if result.returncode != 0:
            return 'Unknown'

        virt = ', '.join(line.strip() for line in result.stdout.splitlines() if line.strip())

        return virt if virt else 'Bare-metal'


    def get_uptime(self) -> float:
        """Return the host uptime in seconds"""
        try:
            return psutil.boot_time()
        except Exception as e:
            raise LinupdateException('could not get system uptime: ' + str(e)) from e


    def get_cpu_info(self) -> str:
        """Return the CPU information"""
        cpu_info = 'unknown'

        # Get 'model name' line from /proc/cpuinfo
        try:
            with open('/proc/cpuinfo', 'r', encoding='utf-8') as f:
                for line in f:
                    if 'model name' in line:
                        cpu_info = line.split(':')[1].strip()
                        break
        except Exception as e:
            raise LinupdateException('could not get CPU info: ' + str(e)) from e

        # Get number of CPU cores
        try:
            cpu_cores = os.cpu_count()
            if cpu_cores:
                cpu_info += ' (' + str(cpu_cores) + ' cores)'
        except Exception as e:
            raise LinupdateException('could not get number of CPU cores: ' + str(e)) from e

        return cpu_info


    def get_memory_info(self) -> str:
        """Return the total memory in GB"""
        try:
            mem = psutil.virtual_memory()
            total_mem_gb = mem.total / (1024 ** 3)  # Convert bytes to GB
            return f"{total_mem_gb:.2f} GB"
        except Exception as e:
            raise LinupdateException('could not get memory info: ' + str(e)) from e


    def get_network_info(self) -> dict:
        """Returns a dictionary with network interfaces as keys and their IP and MAC addresses as values."""
        network = {}

        try:
            addrs = psutil.net_if_addrs()

            # Main IP is the source address the kernel would use to reach the Internet
            main_ip = None
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    # UDP connect() sends no packet, it only triggers the route lookup
                    s.connect(('1.1.1.1', 80))
                    main_ip = s.getsockname()[0]
            except OSError:
                pass

            for iface, addr_list in addrs.items():
                network[iface] = {'ipv4': None, 'ipv6': None, 'mac': None, 'main': False, 'addresses': []}
                for addr in addr_list:
                    if addr.family == socket.AF_INET:
                        # Do not overwrite the main IP if the interface has several IPv4 addresses
                        if not network[iface]['main']:
                            network[iface]['ipv4'] = addr.address
                        if addr.address == main_ip:
                            network[iface]['main'] = True
                        network[iface]['addresses'].append(addr.address)
                    elif addr.family == socket.AF_INET6:
                        # Remove the zone index of link-local addresses (e.g. fe80::1%eth0)
                        address = addr.address.split('%')[0]
                        network[iface]['ipv6'] = address
                        network[iface]['addresses'].append(address)
                    elif addr.family == psutil.AF_LINK:
                        network[iface]['mac'] = addr.address
        except Exception as e:
            raise LinupdateException('could not get network info: ' + str(e)) from e

        return network


    def get_main_ip(self) -> tuple:
        """Return the main IPv4 address and its interface as a tuple (ip, interface), or (None, None) if not found"""
        for iface, info in self.get_network_info().items():
            if info['main']:
                return info['ipv4'], iface

        return None, None


    def get_fqdn(self) -> str:
        """Return the FQDN of the host, without DNS reverse lookup when possible"""
        hostname = socket.gethostname()

        # The hostname is already a FQDN (configured as such on the host)
        if '.' in hostname:
            return hostname

        # Canonical name of the hostname, found by forward resolution only (/etc/hosts, then DNS with the search domains):
        # socket.getfqdn() returns the name of a DNS reverse lookup of the host IP, wrong if the PTR record is wrong
        try:
            for result in socket.getaddrinfo(hostname, None, 0, 0, 0, socket.AI_CANONNAME):
                if '.' in result[3]:
                    return result[3]
        except (OSError, UnicodeError):
            pass

        # Fallback: name found by DNS reverse lookup of the host IP, or the hostname itself
        return socket.getfqdn(hostname)


    def reboot_required(self) -> Optional[bool]:
        """Return True if the distribution requires a reboot, None if it cannot be checked"""
        # File created by the packages that require a reboot (e.g. the kernel)
        if self.get_os_family() == 'Debian':
            return os.path.isfile('/var/run/reboot-required')

        from src.controllers.package.dnf import Dnf  # pylint: disable=import-outside-toplevel

        # Plugin of dnf (package dnf-plugins-core, or dnf5-plugins on Fedora 41+). It does not need the repositories: use what is in
        # cache, even nothing
        result = Dnf().run_dnf(Dnf.CACHE_ONLY + 'needs-restarting -r')

        if result.returncode == 0:
            return False

        # The exit code is the same if a reboot is required and in case of error (e.g. plugin not installed)
        return True if 'Reboot is required' in result.stdout else None


    def reboot(self) -> None:
        """Reboot the system"""
        try:
            subprocess.run(
                ['reboot'],
                stdout = subprocess.PIPE,
                stderr = subprocess.PIPE,
                universal_newlines = True,
                check = True
            )
        except Exception as e:
            raise LinupdateException('Could not reboot the system: ' + str(e)) from e
