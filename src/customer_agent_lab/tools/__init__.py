"""Tools for the Customer Agent.

Each tool is defined as an interface with interchangeable backends:
local (subprocess, Playwright) and AgentCore (Code Interpreter, Browser).
Tools return structured data; raw screenshots and DOM never enter the agent's context.
"""
