#!/usr/bin/python3 -u
# coding: utf-8

"""linupdate service entry point: run the main service loop or a module agent."""

# Import libraries
import sys

# Import classes
from src.controllers.app.service import Service
from src.controllers.app.service_stop import ServiceStop
from src.controllers.logging import ignore_output_errors, replace_unprintable_characters

replace_unprintable_characters()
ignore_output_errors()

# Run by systemd before stopping the service
if sys.argv[1:] == ['wait-for-update']:
    ServiceStop.wait_for_update()
    sys.exit(0)

# Instantiate Service class
my_service = Service()

# If an argument is passed, execute the corresponding module agent
if len(sys.argv) > 1:
    my_service.run_agent(sys.argv[1])
    sys.exit(0)

# Else, execute main function
my_service.main()

sys.exit(0)
