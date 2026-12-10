import axios from 'axios';
import rybbit from './rybbit';

// In production, use same origin (empty string). In dev, use localhost:8000
const API_BASE_URL = import.meta.env.VITE_API_URL || '';

// Create axios instance
const api = axios.create({
  baseURL: API_BASE_URL,
  headers: {
    'Content-Type': 'application/json',
  },
});

// Add token to requests if available
api.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('token');
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => {
    return Promise.reject(error);
  }
);

// Handle 401 responses (unauthorized)
api.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error.response?.status === 401) {
      rybbit.clearUserId();
      localStorage.removeItem('token');
      localStorage.removeItem('user');
      window.location.href = '/login';
    }
    return Promise.reject(error);
  }
);

// Auth API
export const authAPI = {
  register: (userData) => api.post('/api/auth/register', userData),
  login: (credentials) => api.post('/api/auth/login', credentials),
  googleLogin: (token) => api.post('/api/auth/google', { token }),
  getCurrentUser: () => api.get('/api/auth/me'),
};

// Courses API
export const coursesAPI = {
  search: (query, termCode) => {
    const params = {};
    if (query) params.query = query;
    if (termCode) params.term_code = termCode;
    return api.get('/api/courses', { params });
  },
  getBycrn: (crn, termCode) => api.get(`/api/courses/${crn}`, {
    params: termCode ? { term_code: termCode } : {},
  }),
};

// Term API - the current term is picked automatically by the backend
export const termAPI = {
  getCurrent: () => api.get('/api/term'),
};

// Tracks API
export const tracksAPI = {
  create: (trackData) => api.post('/api/tracks', trackData),
  getAll: () => api.get('/api/tracks'),
  update: (trackId, updateData) => api.patch(`/api/tracks/${trackId}`, updateData),
  delete: (trackId) => api.delete(`/api/tracks/${trackId}`),
};

// Grades API
export const gradesAPI = {
  getByCourseCode: (courseCode) => api.get(`/api/grades/${encodeURIComponent(courseCode)}`),
  search: (params) => api.get('/api/grades', { params }),
};

export default api;
