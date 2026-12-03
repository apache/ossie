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

from importlib.metadata import PackageNotFoundError, version

from ossie.models import (
    OssieAIContext,
    OssieAIContextObject,
    OssieCardinality,
    OssieConceptComponent,
    OssieConceptMapping,
    OssieConceptType,
    OssieDataset,
    OssieDatasetDocument,
    OssieDatasetReference,
    OssieDataType,
    OssieDefaultAggregation,
    OssieDesiredDirection,
    OssieDialect,
    OssieDialectExpression,
    OssieDimension,
    OssieDocument,
    OssieExpression,
    OssieField,
    OssieFieldExtendedMetadata,
    OssieLinkMapping,
    OssieMetric,
    OssieMetricExtendedMetadata,
    OssieMultiplicity,
    OssieNonportableExtension,
    OssieObjectMapping,
    OssieOntologyMapping,
    OssieOntologyModel,
    OssieOntologyRelationship,
    OssieReferentMapping,
    OssieRelationship,
    OssieRole,
    OssieSemanticModel,
    OssieSplitSemanticModel,
    OssieTimeGranularity,
    OssieVendor,
    OssieVersion,
)

try:
    __version__ = version("apache-ossie")
except PackageNotFoundError:
    __version__ = "unknown"

__all__ = [
    "OssieAIContext",
    "OssieAIContextObject",
    "OssieCardinality",
    "OssieConceptComponent",
    "OssieConceptMapping",
    "OssieConceptType",
    "OssieNonportableExtension",
    "OssieDataset",
    "OssieDatasetDocument",
    "OssieDatasetReference",
    "OssieDataType",
    "OssieDefaultAggregation",
    "OssieDesiredDirection",
    "OssieDialect",
    "OssieDialectExpression",
    "OssieDimension",
    "OssieDocument",
    "OssieExpression",
    "OssieField",
    "OssieFieldExtendedMetadata",
    "OssieLinkMapping",
    "OssieMetric",
    "OssieMetricExtendedMetadata",
    "OssieMultiplicity",
    "OssieObjectMapping",
    "OssieOntologyMapping",
    "OssieOntologyModel",
    "OssieOntologyRelationship",
    "OssieReferentMapping",
    "OssieRelationship",
    "OssieRole",
    "OssieSemanticModel",
    "OssieSplitSemanticModel",
    "OssieTimeGranularity",
    "OssieVendor",
    "OssieVersion",
]
