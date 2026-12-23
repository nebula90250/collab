"""Unit tests for the dependency-free keccak-256 implementation."""

from app.chain.keccak import event_signature, keccak256, selector

# Vectors computed with an independent implementation (pycryptodome's keccak).
EMPTY_HASH = 'c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470'
ABC_HASH = '4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45'
LONG_HASH = '96ea54061def936c4be90b518992fdc6f12f535068a256229aca54267b4d084d'  # 'a' * 200


def test_known_keccak_vectors():
    assert keccak256(b'').hex() == EMPTY_HASH
    assert keccak256(b'abc').hex() == ABC_HASH
    # input longer than one rate block (136 bytes) exercises multi-block absorption
    assert keccak256(b'a' * 200).hex() == LONG_HASH


def test_keccak_returns_32_bytes():
    digest = keccak256(b'collab')
    assert isinstance(digest, bytes) and len(digest) == 32


def test_function_selectors():
    assert selector('transfer', ['address', 'uint256']) == '0xa9059cbb'
    assert selector('approve', ['address', 'uint256']) == '0x095ea7b3'
    assert selector('balanceOf', ['address']) == '0x70a08231'
    assert selector('buy', []) == '0xa6f2ae3a'
    assert selector('acceptTask', ['uint256']) == '0x1bf6912d'
    assert selector('createTask', ['uint128', 'uint64', 'string', 'string']) == '0x52d70b9c'
    assert selector('submitWork', ['uint256', 'string']) == '0xda8accf9'
    assert selector('resolveDispute', ['uint256', 'uint128', 'string']) == '0x0aad80dc'


def test_event_signatures_match_contract_topics():
    assert event_signature('Transfer', ['address', 'address', 'uint256']) == (
        '0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef'
    )
    assert event_signature('TaskCreated', ['uint256', 'address', 'uint128', 'string']) == (
        '0x332e9382974cc30b9bf4077beb88d59c451b5bf8feb816ee81203bd33d0fe692'
    )
    assert event_signature('Workflow', ['uint256', 'address', 'uint8', 'uint64', 'string']) == (
        '0x6a3ca58dae3e0ff96c5c2ae1d87532d2d916d73d3e093d3fc700f92c850b503a'
    )
    assert event_signature('TaskPaid', ['uint256', 'address', 'uint128', 'uint128']) == (
        '0x3c70a91c37427101da26e88fc4a4c46015f1e2a9919f84e54c514b55fc35f61a'
    )
    assert event_signature('TimeoutClaimed', ['uint256', 'address', 'uint128']) == (
        '0xdb1e35b5bfe3ffcad5f1611bf1e24e6373389e5b106dc1628caaf85246608034'
    )


def test_signature_formats():
    assert selector('foo', ['uint256']).startswith('0x') and len(selector('foo', ['uint256'])) == 10
    assert event_signature('Bar', []).startswith('0x') and len(event_signature('Bar', [])) == 66
