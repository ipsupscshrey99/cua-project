# Analysis report: fineract-command-test

- Repository: `fineract`
- Selected path: `fineract-command-test`
- Analysis status: **partial**
- Analyzed source files: 15
- Languages: java
- Selected tools: CodeGraphContext

## Graph summary

- Symbols: 179
- Relationships: 252
- Calls: 8
- Internal dependencies: 122
- Outgoing external references: 238
- Incoming external candidates: 58

## Main classes

- `CommandBaseTest` — `src/main/java/org/apache/fineract/command/test/CommandBaseTest.java`:36
- `DummyApiController` — `src/main/java/org/apache/fineract/command/test/sample/api/DummyApiController.java`:40
- `DummyExceptionHandler` — `src/main/java/org/apache/fineract/command/test/sample/api/DummyExceptionHandler.java`:42
- `DummyCommand` — `src/main/java/org/apache/fineract/command/test/sample/command/DummyCommand.java`:26
- `DummyErrorCommand` — `src/main/java/org/apache/fineract/command/test/sample/command/DummyErrorCommand.java`:26
- `DummyError` — `src/main/java/org/apache/fineract/command/test/sample/data/DummyError.java`:29
- `DummyErrorRequest` — `src/main/java/org/apache/fineract/command/test/sample/data/DummyErrorRequest.java`:30
- `DummyErrorResponse` — `src/main/java/org/apache/fineract/command/test/sample/data/DummyErrorResponse.java`:29
- `DummyRequest` — `src/main/java/org/apache/fineract/command/test/sample/data/DummyRequest.java`:30
- `DummyResponse` — `src/main/java/org/apache/fineract/command/test/sample/data/DummyResponse.java`:29
- `DummyException` — `src/main/java/org/apache/fineract/command/test/sample/exception/DummyException.java`:21
- `DummyCommandHandler` — `src/main/java/org/apache/fineract/command/test/sample/handler/DummyCommandHandler.java`:31
- `DummyErrorCommandHandler` — `src/main/java/org/apache/fineract/command/test/sample/handler/DummyErrorCommandHandler.java`:30
- `DefaultDummyService` — `src/main/java/org/apache/fineract/command/test/sample/service/DefaultDummyService.java`:28

## Main functions and methods

- `configure` — `src/main/java/org/apache/fineract/command/test/CommandBaseTest.java`:55
- `mariadb` — `src/main/java/org/apache/fineract/command/test/CommandBaseTest.java`:78
- `mysql` — `src/main/java/org/apache/fineract/command/test/CommandBaseTest.java`:90
- `postgres` — `src/main/java/org/apache/fineract/command/test/CommandBaseTest.java`:67
- `requireDocker` — `src/main/java/org/apache/fineract/command/test/CommandBaseTest.java`:62
- `dummyAsync` — `src/main/java/org/apache/fineract/command/test/sample/api/DummyApiController.java`:62
- `dummySync` — `src/main/java/org/apache/fineract/command/test/sample/api/DummyApiController.java`:49
- `handleRuntimeException` — `src/main/java/org/apache/fineract/command/test/sample/api/DummyExceptionHandler.java`:49
- `DummyException` — `src/main/java/org/apache/fineract/command/test/sample/exception/DummyException.java`:23
- `fallback` — `src/main/java/org/apache/fineract/command/test/sample/handler/DummyCommandHandler.java`:44
- `handle` — `src/main/java/org/apache/fineract/command/test/sample/handler/DummyCommandHandler.java`:38
- `handle` — `src/main/java/org/apache/fineract/command/test/sample/handler/DummyErrorCommandHandler.java`:35
- `process` — `src/main/java/org/apache/fineract/command/test/sample/service/DefaultDummyService.java`:33
- `process` — `src/main/java/org/apache/fineract/command/test/sample/service/DummyService.java`:26

## External reference limitations

- Incoming references are text matches for selected type names; they are candidates, not compiler-resolved references.

## Tool errors

- LSP: No language servers available for target languages: java
