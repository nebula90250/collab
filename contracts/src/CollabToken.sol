// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title CollabToken ($COLLAB)
/// @notice Testnet ERC20 used to pay for tasks on the Collab freelance platform.
/// @dev Kept dependency-free on purpose so the project can be compiled with plain
///      `solc` / Remix without pulling OpenZeppelin. Includes:
///        - owner-only minting (faucet for testers)
///        - `buy()`: on-chain token <-> native ETH purchase, so testers can
///          actually "buy" tokens on a public testnet without an exchange
///        - paused transfers (emergency stop)
contract CollabToken {
    string public name = "Collab Test Token";
    string public symbol = "COLLAB";
    uint8 public immutable decimals = 18;

    uint256 public totalSupply;
    address public owner;
    bool public paused = false;

    /// @notice Price of 1 whole token in wei. Owner can update it.
    uint256 public pricePerToken = 0.0001 ether;

    /// @notice Address receiving ETH from `buy()`. If zero, the owner receives it.
    address public treasury;

    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    event Transfer(address indexed from, address indexed to, uint256 value);
    event Approval(address indexed owner, address indexed spender, uint256 value);
    event OwnershipTransferred(address indexed previousOwner, address indexed newOwner);
    event TokensSold(address indexed buyer, uint256 tokenAmount, uint256 ethPaid);
    event PriceUpdated(uint256 oldPrice, uint256 newPrice);
    event Paused(bool paused);

    error NotOwner();
    error ContractPaused();
    error ZeroAddress();
    error InsufficientBalance();
    error InsufficientAllowance();
    error NoEthSent();
    error EthTransferFailed();

    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner();
        _;
    }

    modifier notPaused() {
        if (paused) revert ContractPaused();
        _;
    }

    constructor(uint256 initialSupply) {
        owner = msg.sender;
        treasury = msg.sender;
        _mint(msg.sender, initialSupply);
    }

    // ---------------------------------------------------------------------
    // ERC20
    // ---------------------------------------------------------------------

    function transfer(address to, uint256 amount) external notPaused returns (bool) {
        _transfer(msg.sender, to, amount);
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external notPaused returns (bool) {
        uint256 allowed = allowance[from][msg.sender];
        if (allowed != type(uint256).max) {
            if (allowed < amount) revert InsufficientAllowance();
            allowance[from][msg.sender] = allowed - amount;
        }
        _transfer(from, to, amount);
        return true;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        emit Approval(msg.sender, spender, amount);
        return true;
    }

    // ---------------------------------------------------------------------
    // Testnet faucet / purchase
    // ---------------------------------------------------------------------

    /// @notice Buy tokens for native testnet ETH (1 token = pricePerToken wei).
    function buy() external payable notPaused {
        if (msg.value == 0) revert NoEthSent();
        uint256 amount = (msg.value * 10 ** decimals) / pricePerToken;
        _mint(msg.sender, amount);
        emit TokensSold(msg.sender, amount, msg.value);

        address receiver = treasury == address(0) ? owner : treasury;
        (bool ok, ) = receiver.call{value: msg.value}("");
        if (!ok) revert EthTransferFailed();
    }

    /// @notice How many tokens `ethAmount` wei buys right now.
    function tokensForEth(uint256 ethAmount) external view returns (uint256) {
        return (ethAmount * 10 ** decimals) / pricePerToken;
    }

    // ---------------------------------------------------------------------
    // Owner
    // ---------------------------------------------------------------------

    function mint(address to, uint256 amount) external onlyOwner {
        _mint(to, amount);
    }

    function setPricePerToken(uint256 newPrice) external onlyOwner {
        emit PriceUpdated(pricePerToken, newPrice);
        pricePerToken = newPrice;
    }

    function setTreasury(address newTreasury) external onlyOwner {
        treasury = newTreasury;
    }

    function setPaused(bool value) external onlyOwner {
        paused = value;
        emit Paused(value);
    }

    function transferOwnership(address newOwner) external onlyOwner {
        if (newOwner == address(0)) revert ZeroAddress();
        emit OwnershipTransferred(owner, newOwner);
        owner = newOwner;
    }

    // ---------------------------------------------------------------------
    // Internal
    // ---------------------------------------------------------------------

    function _transfer(address from, address to, uint256 amount) private {
        if (to == address(0)) revert ZeroAddress();
        uint256 balance = balanceOf[from];
        if (balance < amount) revert InsufficientBalance();
        unchecked {
            balanceOf[from] = balance - amount;
            balanceOf[to] += amount;
        }
        emit Transfer(from, to, amount);
    }

    function _mint(address to, uint256 amount) private {
        if (to == address(0)) revert ZeroAddress();
        totalSupply += amount;
        unchecked {
            balanceOf[to] += amount;
        }
        emit Transfer(address(0), to, amount);
    }
}
