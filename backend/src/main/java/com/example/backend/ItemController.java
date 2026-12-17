package com.example.backend;

import org.springframework.web.bind.annotation.*;
import java.util.List;

@RestController
@RequestMapping("/api/items")
public class ItemController {
    private final ItemRepository repo;
    public ItemController(ItemRepository repo) { this.repo = repo; }

    @GetMapping  public List<Item> all()              { return repo.findAll(); }
    @PostMapping public Item create(@RequestBody Item i) { return repo.save(i); }
}
