# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Generic, TypeVar

from ossie.ontology.expr import Node
from ossie.ontology.expr.formula.model import (
    AggExpr,
    AggregationMethod,
    ConceptRefHandle,
    Conjunction,
    DatasetFieldHandle,
    DatasetRefHandle,
    Disjunction,
    DotJoinHandle,
    Exists,
    FactRef,
    FunctionCall,
    LiteralHandle,
    Negation,
    RelationshipRefHandle,
    VarHandle,
    WhereExpr,
)
from ossie.ontology.expr.model import BinOp, Expression

# --------------------------------------------------
# Visitor Abstraction for formulas
# --------------------------------------------------

Result = TypeVar("Result")


class GenericVisitor(ABC, Generic[Result]):
    """
    Abstract visitor with handlers for each node type.
    Each handler should return a value of type `Result`.

    Actual behavior (e.g., AST traversal) should be implemented in
    subclasses of `GenericVisitor`.
    """

    @abstractmethod
    def visit_aggexpr(self, node: AggExpr, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_aggregationmethod(self, node: AggregationMethod, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_expression(self, node: Expression, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_binop(self, node: BinOp, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_negation(self, node: Negation, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_conjunction(self, node: Conjunction, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_disjunction(self, node: Disjunction, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_exists(self, node: Exists, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_whereexpr(self, node: WhereExpr, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_varhandle(self, node: VarHandle, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_literalhandle(self, node: LiteralHandle, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_conceptrefhandle(self, node: ConceptRefHandle, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_relationshiprefhandle(self, node: RelationshipRefHandle, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_datasetrefhandle(self, node: DatasetRefHandle, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_datasetfieldhandle(self, node: DatasetFieldHandle, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_factref(self, node: FactRef, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_dotjoinhandle(self, node: DotJoinHandle, parent: Node | None) -> Result:
        pass

    @abstractmethod
    def visit_functioncall(self, node: FunctionCall, parent: Node | None) -> Result:
        pass


class Visitor(GenericVisitor[None]):
    """
    A visitor that just walks the Expression tree, performing no changes.
    """

    def enter(self, node: Node, parent: Node | None = None) -> Visitor:
        """Visit the node, possibly returning a new visitor to be used to visit the node's children."""
        return self

    def leave(self, node: Node, parent: Node | None = None) -> Node:
        """Visit the node after visiting it and its children."""
        return node

    def _walk_node(self, node: Node, parent: Node | None = None):
        # Enter the node, returning a new context.
        v = self.enter(node, parent)

        # Dispatch to the handler for the node.
        # By default the handler traverses the node's children and reconstructs the node.
        node.accept(v, parent)

        self.leave(node, parent)

    def visit_aggexpr(self, node: AggExpr, parent: Node | None):
        self._walk_node(node._method, node)
        for var in node._var_seq:
            self._walk_node(var, node)
        if node._formula is not None:
            self._walk_node(node._formula, node)
        for var in node._group_by:
            self._walk_node(var, node)

    def visit_aggregationmethod(self, node: AggregationMethod, parent: Node | None):
        pass

    def visit_expression(self, node: Expression, parent: Node | None):
        self._walk_node(node._op, node)
        for arg in node._args:
            self._walk_node(arg, node)

    def visit_binop(self, node: BinOp, parent: Node | None):
        pass

    def visit_negation(self, node: Negation, parent: Node | None):
        self._walk_node(node._arg, node)

    def visit_varhandle(self, node: VarHandle, parent: Node | None):
        pass

    def visit_literalhandle(self, node: LiteralHandle, parent: Node | None):
        pass

    def visit_conceptrefhandle(self, node: ConceptRefHandle, parent: Node | None):
        pass

    def visit_relationshiprefhandle(self, node: RelationshipRefHandle, parent: Node | None):
        pass

    def visit_datasetrefhandle(self, node: DatasetRefHandle, parent: Node | None):
        pass

    def visit_datasetfieldhandle(self, node: DatasetFieldHandle, parent: Node | None):
        pass

    def visit_factref(self, node: FactRef, parent: Node | None):
        self._walk_node(node._handle, node)
        for arg in node._args:
            self._walk_node(arg, node)

    def visit_dotjoinhandle(self, node: DotJoinHandle, parent: Node | None):
        self._walk_node(node._handle1, node)
        self._walk_node(node._handle2, node)

    def visit_functioncall(self, node: FunctionCall, parent: Node | None):
        for arg in node._args:
            self._walk_node(arg, node)

    def visit_conjunction(self, node: Conjunction, parent: Node | None):
        self._walk_node(node.left(), node)
        self._walk_node(node.right(), node)

    def visit_disjunction(self, node: Disjunction, parent: Node | None):
        self._walk_node(node.left(), node)
        self._walk_node(node.right(), node)

    def visit_exists(self, node: Exists, parent: Node | None):
        self._walk_node(node.body(), node)

    def visit_whereexpr(self, node: WhereExpr, parent: Node | None):
        self._walk_node(node.expr(), node)
        self._walk_node(node.formula(), node)


class GenericFormulaConverter(GenericVisitor):
    """Base class for formula-to-PyRel converters. Provides shared operator evaluation."""

    @staticmethod
    def _apply_operator(left, op: BinOp, right):
        match op:
            case BinOp.EQ:
                return left == right
            case BinOp.NE:
                return left != right
            case BinOp.LE:
                return left <= right
            case BinOp.GE:
                return left >= right
            case BinOp.PLUS:
                return left + right
            case BinOp.MINUS:
                return left - right
            case BinOp.TIMES:
                return left * right
            case BinOp.DIVIDE:
                return left / right
            case BinOp.LT:
                return left < right
            case BinOp.GT:
                return left > right
            case _:
                raise ValueError(f"Unknown operator: {op}")
