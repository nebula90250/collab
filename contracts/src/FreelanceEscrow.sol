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
///   4. Customer calls `approveAndPay(...)` -> worker receives the payment, any rest is refunded.
///   5. If the customer does nothing for `deliveryPeriod`, the freelancer can call `claimAfterTimeout()`.
///      If the freelancer abandons the task, the customer can call `cancelTask()` and get a refund.
///
/// Every escrow entry keeps its own `balance`, so the contract can be reused across tasks and
/// an accidental token transfer cannot be "claimed" by anybody.
contract CollabEscrow {
    enum TaskStatus {
        None,
        Open,
        InProgress,
        Completed,
        Cancelled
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

    /// @notice Customer is satisfied: pays the freelancer and refunds the unused budget.
    /// @param payAmount Amount sent to the freelancer; must not exceed the escrowed balance.
    function approveAndPay(uint256 taskId, uint128 payAmount)
        external
        nonReentrant
        onlyCustomer(taskId)
        inStatus(taskId, TaskStatus.InProgress)
    {
        Task storage task = _tasks[taskId];
        if (payAmount == 0) revert ZeroAmount();
        if (payAmount > task.balance) revert PaymentExceedsBalance(payAmount, task.balance);

        uint128 refund = task.balance - payAmount;
        task.balance = 0;
        task.status = TaskStatus.Completed;

        _pushTokens(task.freelancer, payAmount);
        if (refund > 0) _pushTokens(task.customer, refund);

        emit TaskPaid(taskId, task.freelancer, payAmount, refund);
    }

    /// @notice Refunds the customer and re-opens the task for other freelancers.
    ///         Allowed while the task is Open or if the assigned freelancer is still within the deadline.
    function cancelTask(uint256 taskId)
        external
        nonReentrant
        onlyCustomer(taskId)
    {
        Task storage task = _tasks[taskId];
        if (task.status == TaskStatus.InProgress && _deadlineReached(task)) {
            // After the deadline the freelancer is entitled to claim, customer cannot cancel anymore.
            revert WrongStatus(taskId, TaskStatus.Open, task.status);
        }
        if (task.status != TaskStatus.Open && task.status != TaskStatus.InProgress) {
            revert WrongStatus(taskId, TaskStatus.Open, task.status);
        }

        uint128 refund = task.balance;
        task.balance = 0;
        task.status = TaskStatus.Cancelled;

        _pushTokens(task.customer, refund);
        emit TaskCancelled(taskId, task.customer, refund);
    }

    // ---------------------------------------------------------------------
    // Freelancer
    // ---------------------------------------------------------------------

    /// @notice Freelancer takes an open task.
    function acceptTask(uint256 taskId) external inStatus(taskId, TaskStatus.Open) {
        Task storage task = _tasks[taskId];
        if (msg.sender == task.customer) revert CustomerCannotWork(taskId);

        task.freelancer = msg.sender;
        task.acceptedAt = uint64(block.timestamp);
        task.status = TaskStatus.InProgress;

        emit TaskAccepted(taskId, msg.sender);
    }

    /// @notice Freelancer waited longer than `deliveryPeriod` without the customer reacting.
    ///         Gets the full escrowed amount.
    function claimAfterTimeout(uint256 taskId)
        external
        nonReentrant
        inStatus(taskId, TaskStatus.InProgress)
    {
        Task storage task = _tasks[taskId];
        if (task.freelancer != msg.sender) revert NotFreelancer(taskId);
        if (!_deadlineReached(task)) revert DeadlineNotReached(taskId);

        uint128 paid = task.balance;
        task.balance = 0;
        task.status = TaskStatus.Completed;

        _pushTokens(task.freelancer, paid);
        emit TimeoutClaimed(taskId, task.freelancer, paid);
    }

    // ---------------------------------------------------------------------
    // Views
    // ---------------------------------------------------------------------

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
        if (task.status != TaskStatus.InProgress) return 0;
        return task.acceptedAt + task.deliveryPeriod;
    }

    // ---------------------------------------------------------------------
    // Internal
    // ---------------------------------------------------------------------

    function _deadlineReached(Task storage task) private view returns (bool) {
        return task.status == TaskStatus.InProgress && block.timestamp >= uint256(task.acceptedAt) + task.deliveryPeriod;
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
