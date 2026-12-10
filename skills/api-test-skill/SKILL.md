---
name: api-test-skill
description: "API testing and validation. Supports REST API, GraphQL, WebSocket testing with automated test generation and response validation. Invoke when user asks to test APIs, validate endpoints, generate API test cases, or perform integration testing."
category: api-testing
---

# API Test Skill - API 测试与验证

Comprehensive guide for API testing including REST API, GraphQL, WebSocket testing. Covers test case generation, response validation, authentication, and automated testing.

## When to Apply

Use this skill when:
- Testing REST API endpoints
- Validating API responses and status codes
- Generating API test cases from OpenAPI/Swagger specs
- Testing GraphQL queries and mutations
- Testing WebSocket connections
- Performing API integration testing
- Testing API authentication and authorization
- Load testing APIs

## Quick Start

### Installation

```bash
# Python
pip install requests pytest pytest-html httpx

# Node.js
npm install axios jest supertest

# Java
# Add to pom.xml: rest-assured, junit
```

### Basic REST API Test

```python
import requests
import pytest

class TestUserAPI:
    BASE_URL = "https://api.example.com"
    
    def test_get_user(self):
        """Test GET /users/{id}"""
        response = requests.get(f"{self.BASE_URL}/users/1")
        
        assert response.status_code == 200
        data = response.json()
        assert "id" in data
        assert "name" in data
        assert "email" in data
    
    def test_create_user(self):
        """Test POST /users"""
        payload = {
            "name": "John Doe",
            "email": "john@example.com"
        }
        response = requests.post(
            f"{self.BASE_URL}/users",
            json=payload
        )
        
        assert response.status_code == 201
        data = response.json()
        assert data["name"] == payload["name"]
        assert "id" in data
    
    def test_update_user(self):
        """Test PUT /users/{id}"""
        payload = {"name": "Jane Doe"}
        response = requests.put(
            f"{self.BASE_URL}/users/1",
            json=payload
        )
        
        assert response.status_code == 200
        assert response.json()["name"] == "Jane Doe"
    
    def test_delete_user(self):
        """Test DELETE /users/{id}"""
        response = requests.delete(f"{self.BASE_URL}/users/1")
        assert response.status_code == 204
```

---

## Test Case Generation

### Generate from OpenAPI Spec

```python
import json
import requests

class APITestGenerator:
    def __init__(self, openapi_spec_path):
        with open(openapi_spec_path, 'r') as f:
            self.spec = json.load(f)
        self.test_cases = []
    
    def generate_tests(self):
        """Generate test cases from OpenAPI spec"""
        paths = self.spec.get('paths', {})
        
        for path, methods in paths.items():
            for method, details in methods.items():
                if method in ['get', 'post', 'put', 'delete', 'patch']:
                    test_case = self._generate_test_case(path, method, details)
                    self.test_cases.append(test_case)
        
        return self.test_cases
    
    def _generate_test_case(self, path, method, details):
        """Generate single test case"""
        test_case = {
            'name': f"test_{method}_{path.replace('/', '_').replace('{', '').replace('}', '')}",
            'method': method.upper(),
            'path': path,
            'summary': details.get('summary', ''),
            'parameters': details.get('parameters', []),
            'request_body': details.get('requestBody', {}),
            'responses': details.get('responses', {}),
            'test_scenarios': self._generate_scenarios(details)
        }
        return test_case
    
    def _generate_scenarios(self, details):
        """Generate test scenarios"""
        scenarios = []
        responses = details.get('responses', {})
        
        # Success scenario
        if '200' in responses or '201' in responses:
            scenarios.append({
                'name': 'success',
                'expected_status': 200 if '200' in responses else 201,
                'description': 'Valid request with expected response'
            })
        
        # Error scenarios
        if '400' in responses:
            scenarios.append({
                'name': 'bad_request',
                'expected_status': 400,
                'description': 'Invalid request parameters'
            })
        
        if '401' in responses:
            scenarios.append({
                'name': 'unauthorized',
                'expected_status': 401,
                'description': 'Missing or invalid authentication'
            })
        
        if '404' in responses:
            scenarios.append({
                'name': 'not_found',
                'expected_status': 404,
                'description': 'Resource not found'
            })
        
        return scenarios
    
    def export_to_pytest(self, output_file='test_api_generated.py'):
        """Export test cases to pytest format"""
        with open(output_file, 'w', encoding='utf-8') as f:
            f.write('import requests\nimport pytest\n\n')
            f.write('BASE_URL = "https://api.example.com"\n\n')
            
            for tc in self.test_cases:
                f.write(f'def {tc["name"]}():\n')
                f.write(f'    """{tc["summary"]}"""\n')
                f.write(f'    # {tc["method"]} {tc["path"]}\n')
                
                for scenario in tc['test_scenarios']:
                    f.write(f'    # Scenario: {scenario["name"]}\n')
                    f.write(f'    # Expected: {scenario["expected_status"]}\n\n')

# Usage
generator = APITestGenerator('openapi.json')
test_cases = generator.generate_tests()
generator.export_to_pytest()
```

---

## Response Validation

### JSON Schema Validation

```python
import jsonschema
from jsonschema import validate

class ResponseValidator:
    def __init__(self):
        self.schemas = {}
    
    def add_schema(self, name, schema):
        """Add JSON schema for validation"""
        self.schemas[name] = schema
    
    def validate_response(self, response_data, schema_name):
        """Validate response against schema"""
        schema = self.schemas.get(schema_name)
        if not schema:
            raise ValueError(f"Schema '{schema_name}' not found")
        
        try:
            validate(instance=response_data, schema=schema)
            return {'valid': True, 'errors': []}
        except jsonschema.exceptions.ValidationError as e:
            return {'valid': False, 'errors': [str(e)]}
    
    def validate_status_code(self, actual, expected):
        """Validate HTTP status code"""
        if actual == expected:
            return {'valid': True}
        return {
            'valid': False,
            'error': f'Expected status {expected}, got {actual}'
        }
    
    def validate_headers(self, headers, required_headers):
        """Validate response headers"""
        missing = [h for h in required_headers if h not in headers]
        if missing:
            return {'valid': False, 'missing': missing}
        return {'valid': True}

# User schema example
user_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "integer"},
        "name": {"type": "string", "minLength": 1},
        "email": {"type": "string", "format": "email"},
        "age": {"type": "integer", "minimum": 0}
    },
    "required": ["id", "name", "email"]
}

validator = ResponseValidator()
validator.add_schema('user', user_schema)

# Validate response
result = validator.validate_response(
    {"id": 1, "name": "John", "email": "john@example.com"},
    'user'
)
```

---

## Authentication Testing

### JWT Token Testing

```python
import jwt
import time

class AuthTestHelper:
    def __init__(self, secret_key):
        self.secret_key = secret_key
    
    def generate_token(self, payload, expires_in=3600):
        """Generate JWT token for testing"""
        payload['exp'] = int(time.time()) + expires_in
        return jwt.encode(payload, self.secret_key, algorithm='HS256')
    
    def generate_expired_token(self, payload):
        """Generate expired token"""
        payload['exp'] = int(time.time()) - 3600
        return jwt.encode(payload, self.secret_key, algorithm='HS256')
    
    def generate_invalid_token(self):
        """Generate invalid token"""
        return "invalid.token.here"
    
    def test_auth_endpoints(self, base_url):
        """Test authentication endpoints"""
        tests = []
        
        # Test without token
        response = requests.get(f"{base_url}/protected")
        tests.append({
            'name': 'no_token',
            'status': response.status_code,
            'expected': 401,
            'passed': response.status_code == 401
        })
        
        # Test with valid token
        valid_token = self.generate_token({'user_id': 1})
        response = requests.get(
            f"{base_url}/protected",
            headers={'Authorization': f'Bearer {valid_token}'}
        )
        tests.append({
            'name': 'valid_token',
            'status': response.status_code,
            'expected': 200,
            'passed': response.status_code == 200
        })
        
        # Test with expired token
        expired_token = self.generate_expired_token({'user_id': 1})
        response = requests.get(
            f"{base_url}/protected",
            headers={'Authorization': f'Bearer {expired_token}'}
        )
        tests.append({
            'name': 'expired_token',
            'status': response.status_code,
            'expected': 401,
            'passed': response.status_code == 401
        })
        
        return tests
```

---

## GraphQL Testing

```python
class GraphQLTestHelper:
    def __init__(self, endpoint):
        self.endpoint = endpoint
    
    def execute_query(self, query, variables=None, headers=None):
        """Execute GraphQL query"""
        payload = {
            'query': query,
            'variables': variables or {}
        }
        
        response = requests.post(
            self.endpoint,
            json=payload,
            headers=headers or {}
        )
        
        return response.json()
    
    def test_query(self, query_name, query, expected_data):
        """Test GraphQL query"""
        result = self.execute_query(query)
        
        errors = result.get('errors', [])
        data = result.get('data', {})
        
        return {
            'name': query_name,
            'passed': len(errors) == 0 and data == expected_data,
            'errors': errors,
            'data': data
        }
    
    def test_mutation(self, mutation_name, mutation, variables, expected_result):
        """Test GraphQL mutation"""
        result = self.execute_query(mutation, variables)
        
        errors = result.get('errors', [])
        data = result.get('data', {})
        
        return {
            'name': mutation_name,
            'passed': len(errors) == 0,
            'errors': errors,
            'data': data
        }

# Usage
graphql = GraphQLTestHelper('https://api.example.com/graphql')

# Test query
query = '''
query GetUser($id: ID!) {
    user(id: $id) {
        id
        name
        email
    }
}
'''
result = graphql.test_query('get_user', query, {'user': {'id': '1', 'name': 'John'}})
```

---

## WebSocket Testing

```python
import websocket
import json
import threading
import time

class WebSocketTestHelper:
    def __init__(self, url):
        self.url = url
        self.messages = []
        self.ws = None
    
    def connect(self):
        """Establish WebSocket connection"""
        self.ws = websocket.create_connection(self.url)
    
    def send(self, message):
        """Send message"""
        if isinstance(message, dict):
            message = json.dumps(message)
        self.ws.send(message)
    
    def receive(self, timeout=5):
        """Receive message with timeout"""
        self.ws.settimeout(timeout)
        try:
            message = self.ws.recv()
            return json.loads(message)
        except websocket.WebSocketTimeoutException:
            return None
    
    def close(self):
        """Close connection"""
        if self.ws:
            self.ws.close()
    
    def test_echo(self, message):
        """Test echo server"""
        self.connect()
        self.send(message)
        response = self.receive()
        self.close()
        
        return {
            'passed': response == message,
            'sent': message,
            'received': response
        }
    
    def test_subscription(self, subscribe_msg, expected_messages, timeout=10):
        """Test subscription"""
        self.connect()
        self.send(subscribe_msg)
        
        received = []
        start_time = time.time()
        
        while time.time() - start_time < timeout and len(received) < len(expected_messages):
            msg = self.receive(timeout=1)
            if msg:
                received.append(msg)
        
        self.close()
        
        return {
            'passed': len(received) >= len(expected_messages),
            'expected_count': len(expected_messages),
            'received_count': len(received),
            'messages': received
        }
```

---

## Load Testing

```python
import concurrent.futures
import time
import statistics

class APILoadTest:
    def __init__(self, base_url):
        self.base_url = base_url
        self.results = []
    
    def run_load_test(self, endpoint, method='GET', payload=None, 
                      concurrent_users=10, requests_per_user=10):
        """Run load test"""
        self.results = []
        
        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrent_users) as executor:
            futures = []
            
            for _ in range(concurrent_users):
                for _ in range(requests_per_user):
                    future = executor.submit(self._make_request, endpoint, method, payload)
                    futures.append(future)
            
            for future in concurrent.futures.as_completed(futures):
                self.results.append(future.result())
        
        return self._generate_report()
    
    def _make_request(self, endpoint, method, payload):
        """Make single request"""
        start_time = time.time()
        
        try:
            if method == 'GET':
                response = requests.get(f"{self.base_url}{endpoint}")
            elif method == 'POST':
                response = requests.post(f"{self.base_url}{endpoint}", json=payload)
            
            elapsed = time.time() - start_time
            
            return {
                'success': response.status_code < 400,
                'status_code': response.status_code,
                'response_time': elapsed,
                'error': None
            }
        except Exception as e:
            return {
                'success': False,
                'status_code': None,
                'response_time': time.time() - start_time,
                'error': str(e)
            }
    
    def _generate_report(self):
        """Generate load test report"""
        successful = [r for r in self.results if r['success']]
        failed = [r for r in self.results if not r['success']]
        response_times = [r['response_time'] for r in successful]
        
        report = {
            'total_requests': len(self.results),
            'successful': len(successful),
            'failed': len(failed),
            'success_rate': len(successful) / len(self.results) * 100,
            'avg_response_time': statistics.mean(response_times) if response_times else 0,
            'min_response_time': min(response_times) if response_times else 0,
            'max_response_time': max(response_times) if response_times else 0,
            'p95_response_time': self._percentile(response_times, 95) if response_times else 0
        }
        
        return report
    
    def _percentile(self, data, percentile):
        """Calculate percentile"""
        sorted_data = sorted(data)
        index = int(len(sorted_data) * (percentile / 100))
        return sorted_data[index]
```

---

## Best Practices

### Test Organization

```
api_tests/
├── conftest.py
├── test_users.py
├── test_auth.py
├── test_orders.py
├── fixtures/
│   ├── users.json
│   └── orders.json
└── utils/
    ├── api_client.py
    └── validators.py
```

### Common Test Patterns

| Pattern | Use Case | Example |
|---------|----------|---------|
| CRUD Test | Resource lifecycle | Create → Read → Update → Delete |
| Auth Flow | Authentication | Login → Access → Logout |
| Error Cases | Error handling | Invalid input, unauthorized |
| Pagination | List endpoints | First page, last page, middle page |
| Filtering | Search endpoints | Single filter, multiple filters |
| Sorting | List ordering | Ascending, descending |

### HTTP Status Code Assertions

```python
# Success codes
assert response.status_code == 200  # OK
assert response.status_code == 201  # Created
assert response.status_code == 204  # No Content

# Client errors
assert response.status_code == 400  # Bad Request
assert response.status_code == 401  # Unauthorized
assert response.status_code == 403  # Forbidden
assert response.status_code == 404  # Not Found
assert response.status_code == 422  # Unprocessable Entity

# Server errors
assert response.status_code == 500  # Internal Server Error
assert response.status_code == 502  # Bad Gateway
assert response.status_code == 503  # Service Unavailable
```

---

## CI/CD Integration

### GitHub Actions

```yaml
name: API Tests

on: [push, pull_request]

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v3
      
      - name: Set up Python
        uses: actions/setup-python@v4
        with:
          python-version: '3.9'
      
      - name: Install dependencies
        run: pip install requests pytest pytest-html
      
      - name: Run API tests
        run: pytest tests/api/ -v --html=report.html
      
      - name: Upload test report
        uses: actions/upload-artifact@v3
        with:
          name: api-test-report
          path: report.html
```

---

## Troubleshooting

### Common Issues

| Issue | Solution |
|-------|----------|
| Connection timeout | Increase timeout, check network |
| SSL verification | Use `verify=False` for dev (not prod) |
| JSON decode error | Check response content-type |
| 429 Too Many Requests | Add rate limiting, delays between requests |
| CORS errors | Check server CORS configuration |

### Debug Tips

```python
# Enable request logging
import logging
logging.basicConfig(level=logging.DEBUG)

# Print request details
print(f"Request: {response.request.method} {response.request.url}")
print(f"Headers: {response.request.headers}")
print(f"Body: {response.request.body}")

# Print response details
print(f"Status: {response.status_code}")
print(f"Headers: {response.headers}")
print(f"Body: {response.text}")
```
