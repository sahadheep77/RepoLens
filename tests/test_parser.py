import pytest
from pathlib import Path

from app.parser import parse_file, _parse_python, _parse_javascript, _parse_java


class TestJavaParsing:

    def test_java_class_and_fields(self):
        source = """\
package com.example.service;
import com.example.repository.OrderRepository;

public class OrderService {
    private final OrderRepository orderRepository;
    private Long timeoutMs;

    public void processOrder() {
    }
}
"""
        symbols, imports = _parse_java(source)
        assert "com.example.repository.OrderRepository" in imports
        class_sym = next(s for s in symbols if s.kind == "class")
        assert class_sym.name == "OrderService"
        assert class_sym.id == "com.example.service.OrderService"
        assert len(class_sym.fields) == 2
        assert any("orderRepository" in f for f in class_sym.fields)

    def test_java_method_and_signature(self):
        source = """\
package com.example.controller;

public class OrderController {
    public ResponseEntity<Order> checkout(Long id, String coupon) {
        return null;
    }
}
"""
        symbols, imports = _parse_java(source)
        method_sym = next(s for s in symbols if s.kind == "method")
        assert method_sym.name == "checkout"
        assert method_sym.id == "com.example.controller.OrderController#checkout(Long,String)"
        assert "ResponseEntity<Order> checkout" in method_sym.signature

    def test_java_calls_extraction(self):
        source = """\
package com.example.service;
import com.example.repository.OrderRepository;

public class OrderService {
    private final OrderRepository orderRepository;

    public void run(Long id) {
        orderRepository.findById(id);
    }
}
"""
        symbols, imports = _parse_java(source)
        method_sym = next(s for s in symbols if s.kind == "method")
        assert len(method_sym.calls) >= 1
        assert any("OrderRepository#findById" in c for c in method_sym.calls)

    def test_java_this_field_call_resolution(self):
        source = """\
package com.example.service;
import com.example.repository.OrderRepository;

public class OrderService {
    private final OrderRepository orderRepository;

    public void run(Long id) {
        this.orderRepository.findById(id);
        this.helper();
    }

    private void helper() {}
}
"""
        symbols, _ = _parse_java(source)
        run_sym = next(s for s in symbols if s.kind == "method" and s.name == "run")
        assert "com.example.repository.OrderRepository#findById" in run_sym.calls
        assert "com.example.service.OrderService#helper" in run_sym.calls

    def test_java_param_and_local_var_call_resolution(self):
        source = """\
package com.example.service;
import com.example.model.Order;
import com.example.model.Pet;
import com.example.repository.OrderRepository;

public class OrderService {
    private final OrderRepository repo;

    public void run(Order order, OrderRepository altRepo) {
        Order local = order;
        local.getId();
        altRepo.findById(1L);
        this.repo.save(local);
        for (Pet pet : pets) {
            pet.getName();
        }
    }
}
"""
        symbols, _ = _parse_java(source)
        run_sym = next(s for s in symbols if s.kind == "method" and s.name == "run")
        assert "com.example.model.Order#getId" in run_sym.calls
        assert "com.example.repository.OrderRepository#findById" in run_sym.calls
        assert "com.example.repository.OrderRepository#save" in run_sym.calls
        assert "com.example.model.Pet#getName" in run_sym.calls

    def test_java_generic_types_strip_args_for_calls(self):
        source = """\
package com.example.service;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import com.example.model.Pet;

public class PetService {
    private List<Pet> pets;

    public void run(Map<String, Pet> petMap, Optional<Pet> maybePet) {
        pets.size();
        petMap.get("max");
        maybePet.isPresent();
    }
}
"""
        symbols, _ = _parse_java(source)
        run_sym = next(s for s in symbols if s.kind == "method" and s.name == "run")
        assert run_sym.id == "com.example.service.PetService#run(Map<String, Pet>,Optional<Pet>)"
        assert "java.util.List#size" in run_sym.calls
        assert "java.util.Map#get" in run_sym.calls
        assert "java.util.Optional#isPresent" in run_sym.calls

    def test_java_skips_chained_call_receivers(self):
        source = """\
package com.example.client;
import org.springframework.web.client.RestClient;

public class ApiClient {
    public void call() {
        RestClient.builder().baseUrl("http://localhost:8080").build();
    }
}
"""
        symbols, _ = _parse_java(source)
        call_sym = next(s for s in symbols if s.kind == "method" and s.name == "call")
        assert "org.springframework.web.client.RestClient#builder" in call_sym.calls
        assert not any("()" in c for c in call_sym.calls)

    def test_java_enum_and_nested_class_parsing(self):
        source = """\
package com.example;

public enum Status {
    OPEN("open"), CLOSED("closed");

    private final String label;

    Status(String label) { this.label = label; }
    public String getLabel() { return label; }
}

public class Outer {
    public void start() {}

    public static class Inner {
        public void run() { helper(); }
        private void helper() {}
    }
}
"""
        symbols, _ = _parse_java(source)
        ids = {s.id for s in symbols}
        assert "com.example.Status" in ids
        assert "com.example.Status#Status(String)" in ids
        assert "com.example.Status#getLabel()" in ids
        assert "com.example.Outer" in ids
        assert "com.example.Outer#start()" in ids
        assert "com.example.Outer.Inner" in ids
        assert "com.example.Outer.Inner#run()" in ids
        assert "com.example.Outer.Inner#helper()" in ids

        status_sym = next(s for s in symbols if s.id == "com.example.Status")
        assert status_sym.fields == ["private final String label;"]
        inner_run = next(s for s in symbols if s.id == "com.example.Outer.Inner#run()")
        assert inner_run.enclosing_class == "com.example.Outer.Inner"
        assert "com.example.Outer.Inner#helper" in inner_run.calls

    def test_java_varargs_produce_unique_ids(self):
        source = """\
package com.example;

public class Logger {
    public void log(String msg) {}
    public void log(String msg, Object... args) {}
    public void sum(int... nums) {}
    public void tag(@SuppressWarnings("all") String... tags) {}
}
"""
        symbols, _ = _parse_java(source)
        method_ids = [s.id for s in symbols if s.kind == "method"]
        assert "com.example.Logger#log(String)" in method_ids
        assert "com.example.Logger#log(String,Object...)" in method_ids
        assert "com.example.Logger#sum(int...)" in method_ids
        assert "com.example.Logger#tag(String...)" in method_ids
        assert len(method_ids) == len(set(method_ids))

    def test_java_wildcard_and_static_imports(self):
        source = """\
package com.example.app;
import java.util.*;
import com.example.svc.*;
import static com.example.Utils.helper;
import static com.example.Constants.*;

public class Runner {
    private List<String> items;
    private Runner self;

    public void run() {
        helper();
        items.size();
        self.ping();
    }

    public void ping() {}
}
"""
        symbols, imports = _parse_java(source)
        assert "java.util.*" in imports
        assert "com.example.svc.*" in imports
        assert "com.example.Utils" in imports
        assert "com.example.Constants" in imports
        assert "com.example.svc" not in imports

        run_sym = next(s for s in symbols if s.kind == "method" and s.name == "run")
        assert "com.example.Utils#helper" in run_sym.calls
        assert "List#size" in run_sym.calls
        assert "com.example.app.List#size" not in run_sym.calls
        assert "com.example.app.Runner#ping" in run_sym.calls

    def test_java_variable_scope_does_not_leak_and_tracks_try_catch(self):
        source = """\
package com.example;
import com.example.model.User;
import com.example.model.Admin;

public class ScopeDemo {
    private User target, backup;

    public void run(boolean flag) {
        if (flag) {
            Admin target = new Admin();
            target.delete();
        }
        target.read();
        backup.notifyUser();
        try (java.io.InputStream in = null) {
            in.close();
        } catch (IllegalArgumentException e) {
            e.getMessage();
        }
    }
}
"""
        symbols, _ = _parse_java(source)
        run_sym = next(s for s in symbols if s.kind == "method" and s.name == "run")
        assert "com.example.model.Admin#delete" in run_sym.calls
        assert "com.example.model.User#read" in run_sym.calls
        assert "com.example.model.Admin#read" not in run_sym.calls
        assert "com.example.model.User#notifyUser" in run_sym.calls
        assert "java.io.InputStream#close" in run_sym.calls
        assert "java.lang.IllegalArgumentException#getMessage" in run_sym.calls

    def test_java_fully_qualified_types_and_java_lang(self):
        source = """\
package com.example.app;

public class QualifiedDemo {
    private com.other.OrderService svc;

    public void run(java.lang.String raw, String shortStr) {
        svc.save();
        raw.trim();
        shortStr.toLowerCase();
        com.other.Utils.ping();
    }
}
"""
        symbols, _ = _parse_java(source)
        run_sym = next(s for s in symbols if s.kind == "method" and s.name == "run")
        assert "com.other.OrderService#save" in run_sym.calls
        assert "com.example.app.com.other.OrderService#save" not in run_sym.calls
        assert "java.lang.String#trim" in run_sym.calls
        assert "java.lang.String#toLowerCase" in run_sym.calls
        assert "com.other.Utils#ping" in run_sym.calls

    def test_java_nested_class_sees_enclosing_fields(self):
        source = """\
package com.example;
import com.example.repo.ItemRepo;

public class Outer {
    private ItemRepo repo;

    public class Inner {
        public void load() {
            repo.findAll();
        }
    }
}
"""
        symbols, _ = _parse_java(source)
        load_sym = next(s for s in symbols if s.id == "com.example.Outer.Inner#load()")
        assert "com.example.repo.ItemRepo#findAll" in load_sym.calls


class TestPythonParsing:

    def test_simple_function(self):
        source = """\
def hello(name):
    return f"Hello, {name}"
"""
        symbols, imports = _parse_python(source)
        assert len(symbols) == 1
        assert symbols[0].name == "hello"
        assert symbols[0].kind == "function"
        assert symbols[0].start_line == 1

    def test_class_with_methods(self):
        source = """\
class Dog:
    def bark(self):
        print("Woof!")

    def sit(self):
        pass
"""
        symbols, imports = _parse_python(source)
        names = [s.name for s in symbols]
        assert "Dog" in names
        assert "bark" in names
        assert "sit" in names

    def test_import_statement(self):
        source = "import os\nimport sys\n"
        _, imports = _parse_python(source)
        assert "os" in imports
        assert "sys" in imports

    def test_from_import(self):
        source = "from pathlib import Path\nfrom app.utils import hash_file\n"
        _, imports = _parse_python(source)
        assert "pathlib" in imports
        assert "app.utils" in imports

    def test_multiple_functions(self):
        source = """\
def alpha():
    pass

def beta():
    pass

def gamma():
    pass
"""
        symbols, _ = _parse_python(source)
        names = [s.name for s in symbols]
        assert "alpha" in names
        assert "beta" in names
        assert "gamma" in names

    def test_empty_file(self):
        symbols, imports = _parse_python("")
        assert symbols == []
        assert imports == []

    def test_multiline_function_signature(self):
        source = """\
def create_user(
    name: str,
    age: int,
) -> dict:
    return {"name": name, "age": age}
"""
        symbols, _ = _parse_python(source)
        assert len(symbols) == 1
        assert symbols[0].name == "create_user"
        assert symbols[0].signature == "def create_user( name: str, age: int, ) -> dict:"
        assert symbols[0].start_line == 1
        assert symbols[0].end_line == 5

    def test_nested_function_inside_method(self):
        source = """\
class UserService:
    def get_user(self, uid):
        import json
        def format_id():
            return str(uid)
        return format_id()
"""
        symbols, imports = _parse_python(source)
        by_name = {s.name: s for s in symbols}
        assert by_name["get_user"].kind == "method"
        assert by_name["get_user"].id == "UserService#get_user"
        assert by_name["get_user"].enclosing_class == "UserService"
        assert by_name["format_id"].kind == "function"
        assert by_name["format_id"].id == "UserService#get_user.format_id"
        assert by_name["format_id"].enclosing_class is None
        assert "json" in imports

    def test_local_class_inside_function(self):
        source = """\
def make_greeter():
    class Greeter:
        def hello(self):
            return "hi"
    return Greeter()
"""
        symbols, _ = _parse_python(source)
        by_name = {s.name: s for s in symbols}
        assert by_name["make_greeter"].kind == "function"
        assert by_name["Greeter"].kind == "class"
        assert by_name["hello"].kind == "method"
        assert by_name["hello"].id == "Greeter#hello"
        assert by_name["hello"].enclosing_class == "Greeter"


class TestJavaScriptParsing:

    def test_function_declaration(self):
        source = """\
function greet(name) {
    return "Hello " + name;
}
"""
        symbols, _ = _parse_javascript(source)
        assert any(s.name == "greet" and s.kind == "function" for s in symbols)

    def test_arrow_function(self):
        source = "const add = (a, b) => a + b;\n"
        symbols, _ = _parse_javascript(source)
        assert any(s.name == "add" for s in symbols)

    def test_class_declaration(self):
        source = """\
class Animal {
    constructor(name) {
        this.name = name;
    }
    speak() {
        console.log(this.name);
    }
}
"""
        symbols, _ = _parse_javascript(source)
        names = [s.name for s in symbols]
        assert "Animal" in names

    def test_es_module_import(self):
        source = "import express from 'express';\nimport { Router } from 'express';\n"
        _, imports = _parse_javascript(source)
        assert "express" in imports

    def test_require_import(self):
        source = "const fs = require('fs');\nconst path = require('path');\n"
        _, imports = _parse_javascript(source)
        assert "fs" in imports
        assert "path" in imports


class TestParseFile:

    def test_parses_python_file(self, tmp_path):
        source = "def main():\n    pass\n"
        f = tmp_path / "script.py"
        f.write_text(source)

        result = parse_file(f, tmp_path)
        assert result is not None
        assert result.language == "python"
        assert result.path == "script.py"
        assert any(s.name == "main" for s in result.symbols)

    def test_parses_javascript_file(self, tmp_path):
        source = "function run() { return 42; }\n"
        f = tmp_path / "app.js"
        f.write_text(source)

        result = parse_file(f, tmp_path)
        assert result is not None
        assert result.language == "javascript"
        assert any(s.name == "run" for s in result.symbols)

    def test_parses_java_file(self, tmp_path):
        source = "public class Hello { public void say() {} }\n"
        f = tmp_path / "Hello.java"
        f.write_text(source)

        result = parse_file(f, tmp_path)
        assert result is not None
        assert result.language == "java"
        assert any(s.name == "Hello" for s in result.symbols)

    def test_skips_unsupported_extension(self, tmp_path):
        f = tmp_path / "style.css"
        f.write_text("body { color: red; }")
        result = parse_file(f, tmp_path)
        assert result is None

    def test_skips_tiny_file(self, tmp_path):
        f = tmp_path / "empty.py"
        f.write_text("   ")
        result = parse_file(f, tmp_path)
        assert result is None
