# coding: utf-8

"""Configuration options of the command line (e.g. --profile web): check, change, reset and print their value."""

# Import libraries
from argparse import Action, Namespace
from typing import Any, Callable, List
from colorama import Fore, Style

# Import classes
from src.controllers.args_exception import ArgsException

NOT_SET = object() # Default value of an argument that is not passed: not a string, the user can pass any string (e.g. --profile null)


def boolean(option: str, value: str) -> bool:
    """Return the value of a true|false option. Any other value is refused, it must not be taken for its opposite (e.g. yes for false)"""
    if value not in ('true', 'false'):
        raise ArgsException(option + ' must be true or false, not "' + value + '"')

    return value == 'true'


class JoinAction(Action):
    """Join the values of an option holding a list when it is passed several times (e.g. --exclude nginx --exclude php), instead of keeping the last one"""
    def __call__(self, parser: Any, namespace: Namespace, values: Any, option_string: Any = None) -> None:
        previous = getattr(namespace, self.dest)

        if previous is not NOT_SET and previous:
            values = previous + ',' + values if values else previous

        setattr(namespace, self.dest, values)


class Setting:
    """A configuration option: it prints the current value when it is passed without value, otherwise it changes it"""
    def __init__(self, name: str, default: Any, getter: Callable, setter: Callable, current: str, changed: str,
                 check: Callable = str, text: Callable = str, error: str = '') -> None:
        self.name = name        # Name of the option, without the leading dashes
        self.default = default  # Value set by --reset, the one of the configuration templates
        self.getter = getter
        self.setter = setter
        self.current = current  # Message printing the current value
        self.changed = changed  # Message printing the new value, and the previous one ({old})
        self.check_value = check
        self.text = text        # Return the text to print for a value
        self.error = error      # Beginning of the error messages


    def check(self, value: str) -> Any:
        """Return the value to set, raise an exception if the one passed is not valid"""
        try:
            return self.check_value(value)
        except Exception as e:
            raise ArgsException(self.error + str(e)) from e


    def color(self, value: Any) -> str:
        """Return the colored text to print for a value"""
        return Fore.GREEN + self.text(value) + Style.RESET_ALL


    def print_current(self) -> None:
        """Print the current value"""
        try:
            print(self.current.format(self.color(self.getter())), end='\n\n')
        except Exception as e:
            raise ArgsException(self.error + str(e)) from e


    def change(self, value: Any, reset: bool = False) -> None: # pylint: disable=unused-argument
        """Change the value and print it. The value replaces the current one anyway, reset only matters for a list"""
        try:
            old = self.color(self.getter()) if '{old}' in self.changed else ''
            self.setter(value)
            print(self.changed.format(self.color(value), old=old), end='\n\n')
        except Exception as e:
            raise ArgsException(self.error + str(e)) from e


class BooleanSetting(Setting):
    """A true|false configuration option"""
    def __init__(self, name: str, *args: Any, states: tuple = (Fore.GREEN + 'enabled', Fore.YELLOW + 'disabled'), **kwargs: Any) -> None:
        super().__init__(name, *args, check=lambda value: boolean('--' + name, value), **kwargs)
        self.states = states    # Texts to print when it is true and when it is false


    def color(self, value: Any) -> str:
        """Return the colored text to print for a value"""
        return self.states[0 if value else 1] + Style.RESET_ALL


class ListSetting(Setting):
    """A configuration option holding a list: the comma separated values are added to it, or replace it if it is also reset"""
    def __init__(self, name: str, *args: Any, **kwargs: Any) -> None:
        super().__init__(name, '', *args, **kwargs)


    def print_items(self, title: str) -> None:
        """Print the title and the current items"""
        print(title + Fore.GREEN)

        for item in self.getter() or ['None']:
            print(' ▪ ' + item)

        print(Style.RESET_ALL)


    def print_current(self) -> None:
        """Print the current items"""
        try:
            self.print_items(self.current)
        except Exception as e:
            raise ArgsException(self.error + str(e)) from e


    def change(self, value: Any, reset: bool = False) -> None:
        """Add the values to the list, or replace the list in a single write if it is reset, then print it"""
        try:
            if reset:
                self.setter(value, replace=True)
            else:
                self.setter(value)

            self.print_items(self.changed)
        except Exception as e:
            raise ArgsException(self.error + str(e)) from e


class Settings:
    """The configuration options passed in a command"""
    def __init__(self, settings: List[Setting], args: Namespace) -> None:
        """Check all the values before changing anything: either all the options are applied, or none of them"""
        self.settings = {setting.name: setting for setting in settings}
        self.names_to_reset = self.get_names_to_reset(args.reset)
        self.values = {}    # Values passed, None to print the current one

        for name, setting in self.settings.items():
            value = getattr(args, name.replace('-', '_'))

            if value is NOT_SET:
                continue

            # An empty value (e.g. an empty variable in a script) must never change anything, --reset is made for that
            if value is not None and not value.strip(' ,'):
                if name not in self.names_to_reset:
                    print(Fore.YELLOW + 'Warning: the empty value of --' + name + ' is ignored' + Style.RESET_ALL, end='\n\n')

                value = None

            self.values[name] = None if value is None else setting.check(value)


    def get_names_to_reset(self, names: Any) -> List[str]:
        """Return the names of the options passed to --reset (separated by commas)"""
        if names is NOT_SET:
            return []

        names_to_reset = [name.strip() for name in (names or '').split(',') if name.strip()]
        available = ' (available: ' + ', '.join(self.settings) + ')'

        if not names_to_reset:
            raise ArgsException('--reset requires the name of the options to reset, without dashes and separated by commas' + available)

        for name in names_to_reset:
            if name not in self.settings:
                raise ArgsException('cannot reset unknown option ' + name + available)

        return names_to_reset


    def apply(self, *names: str) -> List[str]:
        """Reset, change or print the given options if they are passed (all the options by default), return the changed ones"""
        changed = []

        for name in names or self.settings:
            setting = self.settings[name]
            value = self.values.get(name)
            reset = name in self.names_to_reset

            if value is not None:
                setting.change(value, reset)
            elif reset:
                setting.change(setting.default, reset)

            if value is not None or reset:
                changed.append(name)

            if name in self.values and value is None:
                setting.print_current()

        return changed
