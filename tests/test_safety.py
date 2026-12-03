import pytest

from websearch_mcp.safety import BlockedAddress, check_public


def fake(*ips):
    async def resolver(host):
        return set(ips)

    return resolver


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1", "10.0.0.5", "10.1.2.3", "169.254.1.1", "169.254.169.254",
        "100.64.0.1", "224.0.0.1", "0.0.0.0", "172.16.0.1", "::1", "fd00::1",
        "fe80::1", "::ffff:192.168.1.10", "::ffff:127.0.0.1", "ff02::1",
    ],
)
async def test_private_blocked_via_resolver(ip):
    with pytest.raises(BlockedAddress):
        await check_public("example.test", fake(ip))


@pytest.mark.parametrize("ip", ["93.184.216.34", "2606:4700::1"])
async def test_public_passes(ip):
    await check_public("example.test", fake(ip))


async def test_mixed_public_and_private_blocked():
    with pytest.raises(BlockedAddress):
        await check_public("example.test", fake("93.184.216.34", "10.0.0.1"))


async def test_empty_resolution_blocked():
    with pytest.raises(BlockedAddress):
        await check_public("example.test", fake())


@pytest.mark.parametrize("host", ["127.0.0.1", "10.1.2.3", "[::1]", "::1", "::ffff:10.0.0.1"])
async def test_literal_ip_checked_without_dns(host):
    async def boom(h):
        raise AssertionError("DNS must not be used for literal IPs")

    with pytest.raises(BlockedAddress):
        await check_public(host, boom)


async def test_literal_public_ip_no_dns():
    async def boom(h):
        raise AssertionError("no dns")

    await check_public("93.184.216.34", boom)
    await check_public("[2606:4700::1]", boom)


async def test_weird_ipv4_notation_resolved_then_blocked():
    # "2130706433" is not a literal per ipaddress; getaddrinfo would turn it into 127.0.0.1
    with pytest.raises(BlockedAddress):
        await check_public("2130706433", fake("127.0.0.1"))


@pytest.mark.parametrize(
    "ip",
    ["64:ff9b::c0a8:0101", "64:ff9b::7f00:1", "2002:c0a8:0101::1", "2002:7f00:1::", "::c0a8:0101",
     "::7f00:1", "fec0::1", "64:ff9b:1::1", "::ffff:0:7f00:1"],
)
async def test_transition_and_deprecated_ranges_blocked(ip):
    with pytest.raises(BlockedAddress):
        await check_public("example.test", fake(ip))


@pytest.mark.parametrize("ip", ["64:ff9b::5db8:d822", "2002:5db8:d822::1"])
async def test_transition_with_public_embedded_ipv4_passes(ip):
    await check_public("example.test", fake(ip))


async def test_zone_id_literal_blocked():
    async def boom(h):
        raise AssertionError("no dns")

    with pytest.raises(BlockedAddress):
        await check_public("fe80::1%25eth0", boom)
    with pytest.raises(BlockedAddress):
        await check_public("[fe80::1%eth0]", boom)
