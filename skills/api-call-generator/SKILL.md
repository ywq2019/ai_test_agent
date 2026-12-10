---
name: "api-call-generator"
description: "API call generator for creating HTTP requests and handling API integrations. Invoke when user needs to generate API calls, handle request/response, or integrate with backend services."
---

# API Call Generator

This skill generates API calls and handles HTTP requests for integrating with backend services, supporting various HTTP methods, authentication, and data formats.

## Features

### 1. HTTP Methods
- **GET** - Retrieve data
- **POST** - Create resources
- **PUT** - Update resources
- **DELETE** - Remove resources
- **PATCH** - Partial updates

### 2. Request Configuration
- **Headers**
  - Content-Type
  - Authorization
  - Custom headers
  - CORS handling

- **Query Parameters**
  - URL encoding
  - Array parameters
  - Nested objects
  - Pagination

- **Request Body**
  - JSON
  - Form data
  - Multipart
  - URL encoded

### 3. Response Handling
- **Success Responses**
  - JSON parsing
  - Status code checking
  - Data transformation
  - TypeScript interfaces

- **Error Handling**
  - HTTP errors
  - Network errors
  - Timeout handling
  - Retry logic

### 4. Authentication
- **Bearer Token**
- **API Key**
- **OAuth 2.0**
- **Basic Auth**

## Implementation Examples

### Fetch API
```javascript
// GET request
async function getUsers(params = {}) {
  const queryString = new URLSearchParams(params).toString();
  const url = `https://api.example.com/users${queryString ? '?' + queryString : ''}`;
  
  try {
    const response = await fetch(url, {
      method: 'GET',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${getToken()}`
      }
    });
    
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    
    return await response.json();
  } catch (error) {
    console.error('Error fetching users:', error);
    throw error;
  }
}

// POST request
async function createUser(userData) {
  try {
    const response = await fetch('https://api.example.com/users', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${getToken()}`
      },
      body: JSON.stringify(userData)
    });
    
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    
    return await response.json();
  } catch (error) {
    console.error('Error creating user:', error);
    throw error;
  }
}
```

### Axios
```javascript
import axios from 'axios';

// Create axios instance
const apiClient = axios.create({
  baseURL: 'https://api.example.com',
  timeout: 10000,
  headers: {
    'Content-Type': 'application/json'
  }
});

// Request interceptor
apiClient.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('token');
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => Promise.reject(error)
);

// Response interceptor
apiClient.interceptors.response.use(
  (response) => response.data,
  (error) => {
    if (error.response) {
      // Server responded with error status
      console.error('Response error:', error.response.data);
      
      if (error.response.status === 401) {
        // Handle unauthorized
        localStorage.removeItem('token');
        window.location.href = '/login';
      }
    } else if (error.request) {
      // Request made but no response
      console.error('Network error:', error.request);
    } else {
      // Error in request configuration
      console.error('Request error:', error.message);
    }
    
    return Promise.reject(error);
  }
);

// API methods
export const userApi = {
  getUsers: (params) => apiClient.get('/users', { params }),
  getUserById: (id) => apiClient.get(`/users/${id}`),
  createUser: (data) => apiClient.post('/users', data),
  updateUser: (id, data) => apiClient.put(`/users/${id}`, data),
  deleteUser: (id) => apiClient.delete(`/users/${id}`)
};
```

### React Hook
```javascript
import { useState, useEffect, useCallback } from 'react';

function useApi(url, options = {}) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const execute = useCallback(async (body) => {
    setLoading(true);
    setError(null);
    
    try {
      const response = await fetch(url, {
        ...options,
        headers: {
          'Content-Type': 'application/json',
          ...options.headers
        },
        body: body ? JSON.stringify(body) : undefined
      });
      
      if (!response.ok) {
        throw new Error(`HTTP error! status: ${response.status}`);
      }
      
      const result = await response.json();
      setData(result);
      return result;
    } catch (err) {
      setError(err.message);
      throw err;
    } finally {
      setLoading(false);
    }
  }, [url, options]);

  return { data, loading, error, execute };
}

// Usage
function UserList() {
  const { data: users, loading, error, execute: fetchUsers } = useApi('/api/users');

  useEffect(() => {
    fetchUsers();
  }, [fetchUsers]);

  if (loading) return <div>Loading...</div>;
  if (error) return <div>Error: {error}</div>;
  
  return (
    <ul>
      {users?.map(user => (
        <li key={user.id}>{user.name}</li>
      ))}
    </ul>
  );
}
```

## Best Practices

- Use environment variables for API URLs
- Implement proper error handling
- Add request/response interceptors
- Handle loading and error states
- Implement retry logic for failed requests
- Use TypeScript for type safety
- Cache responses when appropriate