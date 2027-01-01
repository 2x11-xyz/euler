"""Optional, trusted ACP stdio servers. Only explicitly linked text is read."""
import asyncio
import logging
import os

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def servers(configs, cwd):
    # Never print server output, environment values or SDK exception payloads.
    logger = logging.getLogger('mcp')
    logger.propagate = False
    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    if len(configs) > 4:
        raise ValueError
    result = []
    for config in configs:
        if not isinstance(config, dict) or config.get('type', 'stdio') != 'stdio' or not config.get('name'):
            raise ValueError
        raw_env = [] if config.get('env') is None else config['env']
        raw_args = [] if config.get('args') is None else config['args']
        if not isinstance(raw_env, list) or not isinstance(raw_args, list):
            raise ValueError
        env = {k: os.environ[k] for k in ('PATH', 'HOME', 'LANG', 'TMPDIR') if k in os.environ}
        for pair in raw_env:
            env[pair['name']] = pair['value']
        result.append(StdioServerParameters(command=config['command'], args=raw_args,
                                            env=env, cwd=cwd))
    return result


async def _read(server, links, found, remaining):
    with open(os.devnull, 'w') as quiet:
        async with stdio_client(server, errlog=quiet) as streams, ClientSession(*streams) as client:
            hello = await client.initialize()
            if not hello.capabilities.resources:
                return remaining
            cursor = None
            for _ in range(32):
                page = await client.list_resources(cursor=cursor)
                for resource in page.resources:
                    uri = str(resource.uri)
                    if uri not in links:
                        continue
                    if uri in found:
                        raise ValueError('ambiguous resource')
                    reply = await client.read_resource(resource.uri)
                    if not reply.contents:
                        raise ValueError('empty resource')
                    for item in reply.contents:
                        if str(item.uri) != uri or not hasattr(item, 'text'):
                            raise ValueError('expected linked text only')
                        if len(item.text) > remaining:
                            raise ValueError('resource too large')
                        remaining -= len(item.text.encode()) + 1
                        if remaining < 0:
                            raise ValueError('resource too large')
                    found[uri] = '\n'.join(item.text for item in reply.contents)
                cursor = page.nextCursor
                if not cursor:
                    return remaining
            raise ValueError('resource catalog too large')


async def read_links(configs, links, remaining, cancelled):
    # Connections are turn-scoped; no idle MCP process or implicit tool execution.
    found = {}
    for server in configs:
        try:
            remaining = await asyncio.wait_for(_read(server, links, found, remaining), 10)
        except Exception as exc:
            # The SDK may wrap transport errors in an exception group.
            raise ValueError('Cannot read MCP resources') from exc
        finally:
            # Older wait_for can return a result when completion races cancel().
            # Don't start another server or submit the prompt after cancellation.
            if cancelled():
                raise asyncio.CancelledError
    return found
