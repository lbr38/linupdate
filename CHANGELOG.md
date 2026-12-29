# Changelog

<!--
Release notes of each version, the most recent first, under a "## <version>" heading matching the version file.
The section of the current version is used by the CI as the GitHub release notes and as the deb and rpm packages changelog
(see .github/scripts/generate-changelog.sh). Format: "**Section**" lines followed by "- item" lines.
-->

## 3.19.0

**Command line options**

- New `--reset` option, to restore the default value of one or several configuration options, the ones of the reposerver module included (e.g. `--reset hostname,exclude`, `--mod-configure reposerver --reset public-ip`). `None` is still accepted by the options that used it, but it is not documented anymore
- A list can now be replaced in one command, by resetting it and passing the new values (e.g. `--reset exclude --exclude "nginx,php"`). Without `--reset`, the values are still added to the list
- An option taking a list can now be passed several times in the same command (e.g. `--exclude nginx --exclude php`, `--update nginx --update php`): only the last one was taken into account
- Several configuration options can now be passed in the same command (e.g. `--profile web --env dev`, or `--mod-configure reposerver --url <url> --api-key <api-key> --register`): only one of them was applied, the other ones were ignored without any message. All the values are checked first, nothing is changed if one of them is refused
- The API key used to register to the reposerver can now be set in the `LINUPDATE_API_KEY` environment variable instead of `--api-key`, to keep it out of the list of processes
- `--keep-oldconf` now accepts `true` or `false`: the configuration files were always kept, `--keep-oldconf false` replaces them with the ones of the packages (Debian based systems)
- `--mod-enable` and `--mod-disable` now ignore the case of the names and the spaces around them, and check all the names before enabling or disabling a module
- `--debug` was ignored when passed with `--mod-configure`

**Commands that may have to be changed in scripts**

- A configuration option and an update option (e.g. `--dry-run --exclude nginx`) are now refused in the same command: the configuration was changed, then linupdate exited without taking the update option into account. Use two commands. `--assume-yes` and `--debug` are still accepted in any command
- The options taking `true` or `false` now refuse any other value (e.g. `--verify-ssl yes`, `--mail-enable True`), which was read as `false`
- `--exit-on-package-update-error`, `--agent-enable`, `--agent-listen-enable`, `--get-packages-conf-from-reposerver`, `--get-repos-from-reposerver` and `--remove-existing-repos` now print the current value when they are passed without value (or with an empty one), as the other options do: they were set to `false`
- The spaces around the values of a list are now ignored: `--exclude "nginx, php"` did not exclude `php`. Run the command again on the hosts configured this way, the upgrade does not change their configuration
- `--memory-limit` now refuses the values that systemd does not understand (e.g. `512Mo` instead of `512M`): they were ignored, the service had no memory limit anymore (set it again on the hosts configured this way). `--mail-smtp-port` now only accepts a port between 1 and 65535
- The value of a short option must now be separated from it (e.g. `-p web` instead of `-pweb`), so that a long option passed with a single dash is refused: `-yes` was read as `-y -e s` and set the environment to `s`
- An empty value (e.g. an empty variable in a script) still prints the current value of the option without changing it, a warning is now printed
- `--show-config` now masks the token of the reposerver, which can still be read in `/etc/linupdate/modules/reposerver.yml`. It was printed in clear, and saved in the log of the command: the logs of the previous versions (`/var/log/linupdate`) may still contain it

**Packages update**

- Debian based systems: fixed the update of the packages when the reposerver requests it without keeping the configuration files. It failed for a package whose configuration file had been modified, as dpkg asked which one to use. The configuration file of the package is now installed, the modified one is saved with the `.dpkg-old` suffix
- The exclusions and the services to restart retrieved from the reposerver were cleared, then set: an update running meanwhile could read empty lists. They are now replaced at once

**Reposerver module**

- Fixed `--mod-configure reposerver` failing with `reposerver configuration file /etc/linupdate/modules/reposerver.yml does not exist` when the module had never been enabled, or when its configuration file was removed or empty: the default configuration file is now generated

**Other changes**

- Fixed the value `null` being ignored by all the options (e.g. `--profile null`, `--exclude null`, `--update null`): the option was considered as not passed, so linupdate went on with the update of all packages instead of setting the value

## 3.18.0

**Reposerver module**

- The reposerver module now uses the API v3 of the reposerver instead of the API v2 (deprecated): Repomanager 6.3.0 or later is now required, an older reposerver is reported as such. The error returned by the reposerver is now part of the error message (e.g. `Registering failed: You are not allowed to register a host`)
- Installed packages sent to the reposerver now include their architecture and their source package, so that the reposerver can scan them for vulnerabilities.
- Red Hat based systems: fixed the packages history sent to the reposerver, a package name containing a dash followed by a digit was truncated (e.g. `java-17-openjdk-headless` was sent as `java`) and the package name was removed from the repository name (e.g. `@nginx-stable` was sent as `@-stable`)
- Fixed the agent websocket connection not being reopened after it was closed or lost (e.g. reposerver restart). The agent now reconnects by itself after 5 seconds, then waits twice as long after each failed attempt (up to 5 minutes), and logs why the connection was closed
- The agent websocket connection now follows the SSL certificate verification setting of the reposerver module (`--verify-ssl`), as the HTTP requests do: with the verification disabled, the agent could not connect to a reposerver using a self-signed certificate
- The packages history is no longer sent whole every hour and after each package event: the agent asks the reposerver for the last event it received (Repomanager 6.5.0 or later required), reads its history and sends the newer entries
- The agent now detects a lost connection to the reposerver within 45 seconds (websocket ping) and reconnects
- The log of a request is now sent live to the reposerver while the request runs, with its progress (e.g. `Updating packages (3/12)`), if the reposerver accepts it (Repomanager 6.5.0 or later required)
- The log sent with the response to a request is now limited to its last 3 MB: the reposerver ignores the messages larger than 4 MB, a larger log (e.g. full upgrade) prevented it from receiving the response

**Packages update**

- Fixed the update of specific packages requested by the reposerver with a version (e.g. `nginx=1.24.0-1`): the packages were skipped, they are now updated to the requested version. A version with characters that a deb or rpm version cannot hold is refused
- Fixed the detection of a major update (packages excluded on major update): the part of the version before its first dot was compared, revision and suffixes included, so an update of a version without dot was always seen as major (e.g. `5-1` to `5-2`, or `2:101+0~20261021.78` to `2:101+0~20261105.80`). An update is now major when the epoch or the first number of the upstream version changes
- Red Hat based systems: the current and available versions of the packages to update now include the epoch (omitted when 0), as the installed packages sent to the reposerver and as on Debian based systems. A change of epoch is now seen as a major update

**Other changes**

- The hostname identifying the host (sent to the reposerver, mail sender, log file name) no longer comes from a DNS reverse lookup of the host IP, which gave a wrong name when the PTR record was wrong. It is now the hostname itself when configured as a FQDN, otherwise its canonical name found by forward resolution (`/etc/hosts`, then DNS), the reverse lookup being used only when neither gives a domain. A host whose PTR record differs from its configured name may then be reported to the reposerver under another name (https://github.com/lbr38/linupdate/issues/92)
- New `main.hostname` parameter (`--hostname`) to set the hostname identifying the host instead of detecting it
- Bash completion of the `linupdate` options and of their values (`true|false`, modules, reposerver module options after `--mod-configure reposerver`), installed in `/usr/share/bash-completion/completions/linupdate` (requires the `bash-completion` package)
- Fedora: fixed the `linupdate` command and the service failing to start (`bad interpreter: /usr/libexec/platform-python`): the scripts of the rpm package now use `/usr/bin/python3`

## 3.17.6

**Packages update**

- Fixed conditional services reload/restart (service:package): the package pattern now matches the whole name of an updated package, with `*` as wildcard (legacy `.*` still supported)

## 3.17.5

**Reposerver module**

- Added `--behind-nat` and `--public-ip` parameters to declare a host behind a NAT, its public IP (set manually or retrieved automatically) is then sent to the reposerver along with its local IP (Repomanager 6.3.0 required)
- Network information sent to the reposerver now includes all addresses of each interface and identifies the main interface

**Packages update**

- Packages held (`apt-mark hold`) or excluded (`dnf.conf`) by the administrator are now respected and kept: linupdate only removes the exclusions it has set itself, and never modifies `/etc/dnf/dnf.conf` anymore. These packages are never updated, even with `--ignore-exclusions`
- Package exclusion patterns now support the `*` wildcard (e.g. `php*`), for `--exclude`, `--exclude-major` and exclusions retrieved from a reposerver profile. The legacy regex syntax `.*` (e.g. `php.*`) is still supported
- When the packages configuration is retrieved from the reposerver (`get_packages_conf_from_reposerver` enabled), the execution summary and `--exclude` / `--exclude-major` now warn that the local exclusions will be replaced by the reposerver profile ones before the update
- An empty profile or environment (`profile: ''` or `environment: ''`) in `/etc/linupdate/linupdate.yml` is now a configuration error

**Packaging**

- Package removal now stops and disables the linupdate service, and removes the systemd unit file, the `/usr/bin/linupdate` symlink and the files created at runtime in `/opt/linupdate`. The configuration and the logs are kept, purging the deb package (`apt purge linupdate`) also removes `/etc/linupdate` and `/var/log/linupdate`
- Security: linupdate and the package scripts do not create files in `/tmp` anymore (configuration backup during an upgrade, service restart request, packages update log, trigger files), they now use `/opt/linupdate/tmp`, only accessible by root
- The packages now include a changelog (`/usr/share/doc/linupdate/changelog.gz` for deb, `rpm -q --changelog linupdate` for rpm)

**Other changes**

- Code refactoring (snake_case files and modules, pylint compliance)
