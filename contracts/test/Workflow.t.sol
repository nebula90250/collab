// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {CollabEscrow} from "../src/FreelanceEscrow.sol";
import {CollabToken} from "../src/CollabToken.sol";

interface Vm {
    function prank(address sender) external;
    function warp(uint256 time) external;
    function expectRevert() external;
}

contract WorkflowTest {
    Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    address constant worker = address(11);
    address constant arbiter = address(12);
    CollabEscrow escrow;
    CollabToken token;
    uint256 id;

    function setUp() public {
        token = new CollabToken(1200);
        escrow = new CollabEscrow(address(token), arbiter);
        token.approve(address(escrow), 1200);
        id = escrow.createTask(1200, 1 days, "Catalog", "4 images");
        vm.prank(worker);
        escrow.acceptTask(id);
    }

    function submit() private {
        vm.prank(worker);
        escrow.submitWork(id, "Result");
    }

    function testRevisionAndFullPayment() public {
        vm.expectRevert();
        escrow.approveAndPay(id, 1200);
        submit();
        escrow.requestRevision(id, "Adjust size");
        submit();
        vm.expectRevert();
        escrow.approveAndPay(id, 1000);
        escrow.approveAndPay(id, 1200);
        require(token.balanceOf(worker) == 1200);
        require(escrow.getTask(id).status == CollabEscrow.TaskStatus.Completed);
    }

    function testDisputeFreezesAndPaysOnce() public {
        submit();
        escrow.openDispute(id, "Only three images");
        vm.expectRevert();
        escrow.cancelTask(id);
        vm.expectRevert();
        escrow.approveAndPay(id, 1200);
        vm.expectRevert();
        escrow.resolveDispute(id, 900, "Not arbiter");
        vm.warp(block.timestamp + 3 days);
        vm.expectRevert();
        vm.prank(worker);
        escrow.claimAfterTimeout(id);
        vm.expectRevert();
        vm.prank(arbiter);
        escrow.resolveDispute(id, 1201, "Over budget");
        vm.prank(arbiter);
        escrow.resolveDispute(id, 900, "Three out of four");
        require(token.balanceOf(worker) == 900 && token.balanceOf(address(this)) == 300);
        require(token.balanceOf(address(escrow)) == 0);
        vm.expectRevert();
        vm.prank(arbiter);
        escrow.resolveDispute(id, 0, "Again");
    }

    function testFullRefundByArbiter() public {
        vm.prank(worker);
        escrow.openDispute(id, "Cannot continue");
        vm.prank(arbiter);
        escrow.resolveDispute(id, 0, "Refund");
        require(token.balanceOf(address(this)) == 1200);
    }

    function testReviewTimeout() public {
        submit();
        vm.expectRevert();
        vm.prank(worker);
        escrow.claimAfterTimeout(id);
        vm.warp(escrow.deadlineOf(id));
        vm.expectRevert();
        escrow.requestRevision(id, "Too late");
        vm.prank(worker);
        escrow.claimAfterTimeout(id);
        require(token.balanceOf(worker) == 1200);
    }

    function testMissedDelivery() public {
        vm.expectRevert();
        escrow.cancelTask(id);
        vm.warp(escrow.deadlineOf(id));
        vm.expectRevert();
        vm.prank(worker);
        escrow.claimAfterTimeout(id);
        escrow.cancelTask(id);
        require(token.balanceOf(address(this)) == 1200);
    }
}
