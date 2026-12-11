"""Minitel-to-Linux dial-in shell gateway.

The softmodem answers the call and opens one TCP connection per call to this
gateway. The gateway shows a login form on the Minitel, opens an SSH session
to the host the caller names, and carries the shell between the two with the
translation a Minitel needs.
"""

__version__ = "0.1.0"
