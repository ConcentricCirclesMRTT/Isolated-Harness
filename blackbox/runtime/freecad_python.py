#!/opt/pdf/bin/python
"""Run a FreeCAD script with the clean Linux Python ABI required by Debian FreeCAD."""
import os
import sys
env = dict(os.environ)
env['PYTHONPATH'] = '/opt/blackbox/cad-startup:/usr/lib/freecad-python3/lib:/usr/lib/freecad/lib'
env['QT_QPA_PLATFORM'] = 'offscreen'
os.execve('/opt/cad/bin/python', ['/opt/cad/bin/python', *sys.argv[1:]], env)
