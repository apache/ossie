-- Licensed to the Apache Software Foundation (ASF) under one
-- or more contributor license agreements.  See the NOTICE file
-- distributed with this work for additional information
-- regarding copyright ownership.  The ASF licenses this file
-- to you under the Apache License, Version 2.0 (the
-- "License"); you may not use this file except in compliance
-- with the License.  You may obtain a copy of the License at
--
--   http://www.apache.org/licenses/LICENSE-2.0
--
-- Unless required by applicable law or agreed to in writing,
-- software distributed under the License is distributed on an
-- "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
-- KIND, either express or implied.  See the License for the
-- specific language governing permissions and limitations
-- under the License.

-- ============================================================================
-- Data: customers and orders
--
-- Input for the cases whose data violates the declared cardinality (Section
-- 4). Do not change the values: the expected results depend on them.
--
-- customers keeps a row for each version of a customer, so customer_id is not
-- unique, and the table has no key. C1 has two rows in the same region and
-- segment. C2 has two rows that differ in both. O1 and O2 have the same
-- customer and amount, so SUM(DISTINCT amount) is not a substitute for
-- counting each order once.
-- ============================================================================

DROP SCHEMA IF EXISTS history CASCADE;
CREATE SCHEMA history;

CREATE TABLE history.customers (
  customer_id VARCHAR NOT NULL,
  version     INTEGER NOT NULL,
  region      VARCHAR NOT NULL,
  segment     VARCHAR NOT NULL
);

INSERT INTO history.customers VALUES
  ('C1', 1, 'EAST', 'SMB'),
  ('C1', 2, 'EAST', 'SMB'),
  ('C2', 1, 'EAST', 'SMB'),
  ('C2', 2, 'WEST', 'ENTERPRISE'),
  ('C3', 1, 'WEST', 'ENTERPRISE');

CREATE TABLE history.orders (
  order_id    VARCHAR NOT NULL PRIMARY KEY,
  customer_id VARCHAR NOT NULL,
  amount      INTEGER NOT NULL
);

INSERT INTO history.orders VALUES
  ('O1', 'C1', 100),
  ('O2', 'C1', 100),
  ('O3', 'C2',  50),
  ('O4', 'C3', 300);
