// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title CollabEscrow
/// @notice Minimal escrow for a freelance platform working with a project testnet ERC20 token.
///
/// Flow:
///   1. Customer funds its own wallet with $COLLAB (mint by owner, or buy on the testnet DEX).
///   2. Customer approves this contract, then `createTask(...)` pulls the budget into escrow
///      and publishes the task.
///   3. A freelancer calls `acceptTask(...)` and becomes the assigned worker.
///   4. The worker submits a result. The customer may approve or request changes.
///   5. A dispute freezes funds until the independent administrator settles it.
///
/// Every escrow entry keeps its own `balance`, so the contract can be reused across tasks and
/// an accidental token transfer cannot be "claimed" by anybody.
contract CollabEscrow {
    enum TaskStatus {
        None,
        Open,
        InProgress,
        Completed,
        Cancelled,
        Submitted,
        Revision,
        Disputed
    }

    struct Task {
        address customer;
        address freelancer; // address(0) until accepted
        uint128 amount; // total budget locked in escrow
        uint128 balance; // remaining escrowed amount
        uint64 createdAt;
        uint64 acceptedAt;
        uint64 deliveryPeriod; // seconds the freelancer has after accepting
        TaskStatus status;
        string title;
        string description;
    }

    IERC20 public immutable token;
    address public immutable admin;

    uint256 public nextTaskId = 1;
    mapping(uint256 => Task) private _tasks;

    uint64 public constant REVIEW_PERIOD = 2 days;
    mapping(uint256 => uint64) private deadlines;
    event Workflow(uint256 indexed taskId, address indexed actor, uint8 stage, uint64 deadline, string note);

    event TaskCreated(uint256 indexed taskId, address indexed customer, uint128 amount, string title);
    event TaskAccepted(uint256 indexed taskId, address indexed freelancer);
    event TaskPaid(uint256 indexed taskId, address indexed freelancer, uint128 paid, uint128 refund);
    event TaskCancelled(uint256 indexed taskId, address indexed customer, uint128 refund);
    event TimeoutClaimed(uint256 indexed taskId, address indexed freelancer, uint128 paid);

    error ZeroAmount();
    error ZeroAddress();
    error EmptyTitle();
    error InvalidTask(uint256 taskId);
    error WrongStatus(uint256 taskId, TaskStatus expected, TaskStatus actual);
    error NotCustomer(uint256 taskId);
    error NotFreelancer(uint256 taskId);
    error CustomerCannotWork(uint256 taskId);
    error DeadlineNotReached(uint256 taskId);
    error PaymentExceedsBalance(uint256 requested, uint256 available);
    error TransferFailed();
    error Reentrancy();

    bool private _locked;

    modifier nonReentrant() {
        if (_locked) revert Reentrancy();
        _locked = true;
        _;
        _locked = false;
    }

    modifier onlyCustomer(uint256 taskId) {
        if (_tasks[taskId].customer != msg.sender) revert NotCustomer(taskId);
        _;
    }

    modifier inStatus(uint256 taskId, TaskStatus expected) {
        Task storage task = _tasks[taskId];
        if (task.status != expected) revert WrongStatus(taskId, expected, task.status);
        _;
    }

    constructor(address token_, address admin_) {
        if (token_ == address(0) || admin_ == address(0)) revert ZeroAddress();
        token = IERC20(token_);
        admin = admin_;
    }

    // ---------------------------------------------------------------------
    // Customer
    // ---------------------------------------------------------------------

    /// @notice Publishes a task and locks `amount` tokens in escrow.
    /// @dev Requires a prior `token.approve(address(this), amount)`.
    /// @param deliveryPeriod Seconds the freelancer gets to deliver after accepting.
    function createTask(
        uint128 amount,
        uint64 deliveryPeriod,
        string calldata title,
        string calldata description
    ) external nonReentrant returns (uint256 taskId) {
        require(msg.sender != admin, "Arbiter cannot trade");
        require(deliveryPeriod > 0 && deliveryPeriod <= 365 days, "Invalid period");
        if (amount == 0) revert ZeroAmount();
        if (bytes(title).length == 0) revert EmptyTitle();

        taskId = nextTaskId++;
        _tasks[taskId] = Task({
            customer: msg.sender,
            freelancer: address(0),
            amount: amount,
            balance: amount,
            createdAt: uint64(block.timestamp),
            acceptedAt: 0,
            deliveryPeriod: deliveryPeriod,
            status: TaskStatus.Open,
            title: title,
            description: description
        });

        _pullTokens(msg.sender, amount);

        emit TaskCreated(taskId, msg.sender, amount, title);
    }

    function acceptTask(uint256 id) external inStatus(id, TaskStatus.Open) {
        Task storage t = _tasks[id];
        require(msg.sender != admin, "Arbiter cannot trade");
        if (msg.sender == t.customer) revert CustomerCannotWork(id);
        t.freelancer = msg.sender;
        t.acceptedAt = uint64(block.timestamp);
        deadlines[id] = t.acceptedAt + t.deliveryPeriod;
        t.status = TaskStatus.InProgress;
        emit TaskAccepted(id, msg.sender);
    }

    function _change(uint256 id, TaskStatus stage, string calldata note, uint64 deadline) private {
        require(bytes(note).length > 0 && bytes(note).length <= 4000, "Invalid note");
        _tasks[id].status = stage;
        deadlines[id] = deadline;
        emit Workflow(id, msg.sender, uint8(stage), deadline, note);
    }

    function submitWork(uint256 id, string calldata note) external {
        Task storage t = _tasks[id];
        if (msg.sender != t.freelancer) revert NotFreelancer(id);
        require(t.status == TaskStatus.InProgress || t.status == TaskStatus.Revision, "Cannot submit");
        require(block.timestamp < deadlines[id], "Delivery expired");
        _change(id, TaskStatus.Submitted, note, uint64(block.timestamp) + REVIEW_PERIOD);
    }

    function requestRevision(uint256 id, string calldata note)
        external onlyCustomer(id) inStatus(id, TaskStatus.Submitted)
    {
        require(block.timestamp < deadlines[id], "Review expired");
        _change(id, TaskStatus.Revision, note, uint64(block.timestamp) + REVIEW_PERIOD);
    }

    function openDispute(uint256 id, string calldata note) external {
        Task storage t = _tasks[id];
        require(msg.sender == t.customer || msg.sender == t.freelancer, "Not a party");
        require(t.status == TaskStatus.InProgress || t.status == TaskStatus.Revision ||
            t.status == TaskStatus.Submitted, "Cannot dispute");
        if (t.status == TaskStatus.Submitted) require(block.timestamp < deadlines[id], "Review expired");
        _change(id, TaskStatus.Disputed, note, 0);
    }

    function resolveDispute(uint256 id, uint128 paid, string calldata note)
        external nonReentrant inStatus(id, TaskStatus.Disputed)
    {
        require(msg.sender == admin, "Arbiter only");
        _change(id, TaskStatus.Completed, note, 0);
        _settle(id, paid);
    }

    function approveAndPay(uint256 id, uint128 paid)
        external nonReentrant onlyCustomer(id) inStatus(id, TaskStatus.Submitted)
    {
        require(paid == _tasks[id].balance, "Full payment required");
        _settle(id, paid);
    }

    function _settle(uint256 id, uint128 paid) private {
        Task storage t = _tasks[id];
        if (paid > t.balance) revert PaymentExceedsBalance(paid, t.balance);
        uint128 refund = t.balance - paid;
        t.balance = 0;
        t.status = TaskStatus.Completed;
        delete deadlines[id];
        _pushTokens(t.freelancer, paid);
        _pushTokens(t.customer, refund);
        emit TaskPaid(id, t.freelancer, paid, refund);
    }

    function cancelTask(uint256 id) external nonReentrant onlyCustomer(id) {
        Task storage t = _tasks[id];
        require(t.status == TaskStatus.Open ||
            (t.status == TaskStatus.InProgress && block.timestamp >= deadlines[id]), "Cannot cancel");
        uint128 refund = t.balance;
        t.balance = 0;
        t.status = TaskStatus.Cancelled;
        delete deadlines[id];
        _pushTokens(t.customer, refund);
        emit TaskCancelled(id, t.customer, refund);
    }

    function claimAfterTimeout(uint256 id) external nonReentrant inStatus(id, TaskStatus.Submitted) {
        Task storage t = _tasks[id];
        if (msg.sender != t.freelancer) revert NotFreelancer(id);
        if (block.timestamp < deadlines[id]) revert DeadlineNotReached(id);
        uint128 paid = t.balance;
        t.balance = 0;
        t.status = TaskStatus.Completed;
        delete deadlines[id];
        _pushTokens(t.freelancer, paid);
        emit TimeoutClaimed(id, t.freelancer, paid);
    }

    function getTask(uint256 taskId) external view returns (Task memory) {
        Task memory task = _tasks[taskId];
        if (task.status == TaskStatus.None) revert InvalidTask(taskId);
        return task;
    }

    function taskCount() external view returns (uint256) {
        return nextTaskId - 1;
    }

    function deadlineOf(uint256 taskId) external view returns (uint64) {
        Task storage task = _tasks[taskId];
        if (task.status == TaskStatus.None) revert InvalidTask(taskId);
        return deadlines[taskId];
    }

    function _pullTokens(address from, uint256 amount) private {
        _safeTransferFrom(from, address(this), amount);
    }

    function _pushTokens(address to, uint256 amount) private {
        if (amount == 0) return;
        _safeTransfer(to, amount);
    }

    function _safeTransfer(address to, uint256 amount) private {
        (bool ok, bytes memory data) = address(token).call(
            abi.encodeCall(IERC20.transfer, (to, amount))
        );
        if (!ok || (data.length != 0 && !abi.decode(data, (bool)))) revert TransferFailed();
    }

    function _safeTransferFrom(address from, address to, uint256 amount) private {
        (bool ok, bytes memory data) = address(token).call(
            abi.encodeCall(IERC20.transferFrom, (from, to, amount))
        );
        if (!ok || (data.length != 0 && !abi.decode(data, (bool)))) revert TransferFailed();
    }
}

interface IERC20 {
    function transfer(address to, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
    function balanceOf(address owner) external view returns (uint256);
}
